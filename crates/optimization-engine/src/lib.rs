use highs::{HighsModelStatus, RowProblem, Sense};
use serde::{Deserialize, Serialize};
use std::time::Instant;
use thiserror::Error;

#[derive(Debug, Clone, Deserialize)]
pub struct TechnologyProfile {
    pub technology: String,
    /// Fraction of annual contracted energy delivered in each modeled interval.
    pub interval_shares: Vec<f64>,
    pub cost_per_mwh: f64,
    pub max_contract_mwh: f64,
}

#[derive(Debug, Clone, Deserialize)]
pub struct OptimizationRequest {
    pub contract: String,
    pub load_mwh: Vec<f64>,
    pub technologies: Vec<TechnologyProfile>,
    pub grid_cost_per_mwh: f64,
    pub matching_target_pct: Option<f64>,
    pub procurement_budget: Option<f64>,
}

#[derive(Debug, Clone, Serialize)]
pub struct TechnologyDecision {
    pub technology: String,
    pub contracted_energy_mwh: f64,
    pub annual_cost: f64,
    pub interval_generation_mwh: f64,
}

#[derive(Debug, Clone, Serialize)]
pub struct OptimizationResult {
    pub contract: String,
    pub solver: String,
    pub status: String,
    pub objective_value: Option<f64>,
    pub runtime_ms: u128,
    pub modeled_intervals: usize,
    pub matching_target_pct: Option<f64>,
    pub procurement_budget: Option<f64>,
    pub total_load_mwh: f64,
    pub matched_mwh: Option<f64>,
    pub unmatched_mwh: Option<f64>,
    pub surplus_or_curtailment_mwh: Option<f64>,
    pub matching_coverage_pct: Option<f64>,
    pub procurement_cost: Option<f64>,
    pub grid_cost: Option<f64>,
    pub total_cost: Option<f64>,
    pub technologies: Option<Vec<TechnologyDecision>>,
    pub assumptions: Vec<String>,
}

#[derive(Debug, Error)]
pub enum OptimizationError {
    #[error("unsupported optimization contract")]
    Contract,
    #[error("at least one interval and one technology are required")]
    Empty,
    #[error("optimization inputs must be finite and non-negative")]
    InvalidInput,
    #[error("technology interval shares must match load intervals and sum to 1")]
    InvalidProfile,
    #[error("matching target must be between 0 and 100 percent")]
    InvalidTarget,
}

pub fn optimize(request: &OptimizationRequest) -> Result<OptimizationResult, OptimizationError> {
    if request.contract != "hourly.energy.optimization.v1" {
        return Err(OptimizationError::Contract);
    }
    if request.load_mwh.is_empty() || request.technologies.is_empty() {
        return Err(OptimizationError::Empty);
    }
    let finite_nonnegative = |value: f64| value.is_finite() && value >= 0.0;
    if !request.load_mwh.iter().copied().all(finite_nonnegative)
        || !finite_nonnegative(request.grid_cost_per_mwh)
        || request
            .procurement_budget
            .is_some_and(|v| !finite_nonnegative(v))
        || request.technologies.iter().any(|technology| {
            !finite_nonnegative(technology.cost_per_mwh)
                || !finite_nonnegative(technology.max_contract_mwh)
        })
    {
        return Err(OptimizationError::InvalidInput);
    }
    if request
        .matching_target_pct
        .is_some_and(|v| !v.is_finite() || !(0.0..=100.0).contains(&v))
    {
        return Err(OptimizationError::InvalidTarget);
    }
    for technology in &request.technologies {
        if technology.interval_shares.len() != request.load_mwh.len()
            || !technology
                .interval_shares
                .iter()
                .copied()
                .all(finite_nonnegative)
            || (technology.interval_shares.iter().sum::<f64>() - 1.0).abs() > 1e-6
        {
            return Err(OptimizationError::InvalidProfile);
        }
    }

    let start = Instant::now();
    let mut problem = RowProblem::default();
    let tech_columns: Vec<_> = request
        .technologies
        .iter()
        .map(|technology| {
            problem.add_column(technology.cost_per_mwh, 0.0..=technology.max_contract_mwh)
        })
        .collect();
    let match_columns: Vec<_> = request
        .load_mwh
        .iter()
        .map(|load| problem.add_column(0.0, 0.0..=*load))
        .collect();
    let grid_columns: Vec<_> = request
        .load_mwh
        .iter()
        .map(|load| problem.add_column(request.grid_cost_per_mwh, 0.0..=*load))
        .collect();

    for (index, load) in request.load_mwh.iter().copied().enumerate() {
        // Matched renewable plus residual grid supply must meet each interval's load.
        problem.add_row(
            load..=load,
            [(match_columns[index], 1.0), (grid_columns[index], 1.0)],
        );
        // Only the modeled profile energy can be matched; remaining generation is curtailed.
        let mut coefficients = vec![(match_columns[index], 1.0)];
        coefficients.extend(
            request
                .technologies
                .iter()
                .zip(&tech_columns)
                .map(|(technology, column)| (*column, -technology.interval_shares[index])),
        );
        problem.add_row(..=0.0, &coefficients);
    }

    if let Some(target_pct) = request.matching_target_pct {
        let target = request.load_mwh.iter().sum::<f64>() * target_pct / 100.0;
        let coefficients: Vec<_> = match_columns.iter().map(|column| (*column, 1.0)).collect();
        problem.add_row(target.., &coefficients);
    }
    if let Some(budget) = request.procurement_budget {
        let coefficients: Vec<_> = request
            .technologies
            .iter()
            .zip(&tech_columns)
            .map(|(technology, column)| (*column, technology.cost_per_mwh))
            .collect();
        problem.add_row(..=budget, &coefficients);
    }

    let solved = problem.optimise(Sense::Minimise).solve();
    let runtime_ms = start.elapsed().as_millis();
    let status = format!("{:?}", solved.status()).to_lowercase();
    if solved.status() != HighsModelStatus::Optimal {
        return Ok(OptimizationResult {
            contract: "hourly.energy.optimization.v1".into(),
            solver: "HiGHS".into(),
            status,
            objective_value: None,
            runtime_ms,
            modeled_intervals: request.load_mwh.len(),
            matching_target_pct: request.matching_target_pct,
            procurement_budget: request.procurement_budget,
            total_load_mwh: request.load_mwh.iter().sum(),
            matched_mwh: None,
            unmatched_mwh: None,
            surplus_or_curtailment_mwh: None,
            matching_coverage_pct: None,
            procurement_cost: None,
            grid_cost: None,
            total_cost: None,
            technologies: None,
            assumptions: assumptions(request),
        });
    }

    let values = solved.get_solution().columns().to_vec();
    let technology_decisions: Vec<_> = request
        .technologies
        .iter()
        .enumerate()
        .map(|(index, technology)| {
            let volume = values[index];
            TechnologyDecision {
                technology: technology.technology.clone(),
                contracted_energy_mwh: volume,
                annual_cost: volume * technology.cost_per_mwh,
                interval_generation_mwh: volume,
            }
        })
        .collect();
    let match_start = request.technologies.len();
    let grid_start = match_start + request.load_mwh.len();
    let matched = values[match_start..grid_start].iter().sum::<f64>();
    let unmatched = values[grid_start..].iter().sum::<f64>();
    let total_load = request.load_mwh.iter().sum::<f64>();
    let procurement_cost = technology_decisions
        .iter()
        .map(|technology| technology.annual_cost)
        .sum::<f64>();
    let grid_cost = unmatched * request.grid_cost_per_mwh;
    let total_cost = procurement_cost + grid_cost;
    let produced = technology_decisions
        .iter()
        .map(|technology| technology.contracted_energy_mwh)
        .sum::<f64>();
    Ok(OptimizationResult {
        contract: "hourly.energy.optimization.v1".into(),
        solver: "HiGHS".into(),
        status,
        objective_value: Some(total_cost),
        runtime_ms,
        modeled_intervals: request.load_mwh.len(),
        matching_target_pct: request.matching_target_pct,
        procurement_budget: request.procurement_budget,
        total_load_mwh: total_load,
        matched_mwh: Some(matched),
        unmatched_mwh: Some(unmatched),
        surplus_or_curtailment_mwh: Some((produced - matched).max(0.0)),
        matching_coverage_pct: (total_load > 0.0).then_some(100.0 * matched / total_load),
        procurement_cost: Some(procurement_cost),
        grid_cost: Some(grid_cost),
        total_cost: Some(total_cost),
        technologies: Some(technology_decisions),
        assumptions: assumptions(request),
    })
}

fn assumptions(request: &OptimizationRequest) -> Vec<String> {
    vec![
        "Technology profiles are normalized hourly shares of contracted annual energy; they encode timing, not installed capacity.".into(),
        "Renewable generation not matched to load is curtailed without export revenue or storage.".into(),
        "Each technology contract is bounded at twice complete-interval load; this is a model limit, not source capacity.".into(),
        "Grid supply serves all residual load at one user-entered constant price; network and geographic constraints are not modeled.".into(),
        format!("Modeled {} complete intervals; no interpolation or gap filling was applied.", request.load_mwh.len()),
    ]
}

#[cfg(test)]
mod tests {
    use super::*;

    fn request() -> OptimizationRequest {
        OptimizationRequest {
            contract: "hourly.energy.optimization.v1".into(),
            load_mwh: vec![1.0, 1.0],
            technologies: vec![
                TechnologyProfile {
                    technology: "solar".into(),
                    interval_shares: vec![1.0, 0.0],
                    cost_per_mwh: 10.0,
                    max_contract_mwh: 2.0,
                },
                TechnologyProfile {
                    technology: "wind".into(),
                    interval_shares: vec![0.0, 1.0],
                    cost_per_mwh: 20.0,
                    max_contract_mwh: 2.0,
                },
            ],
            grid_cost_per_mwh: 100.0,
            matching_target_pct: Some(100.0),
            procurement_budget: None,
        }
    }

    #[test]
    fn optimal_solution_selects_time_aligned_profiles() {
        let result = optimize(&request()).unwrap();
        assert_eq!(result.status, "optimal");
        assert!((result.matching_coverage_pct.unwrap() - 100.0).abs() < 1e-6);
        assert!((result.total_cost.unwrap() - 30.0).abs() < 1e-6);
        let decisions = result.technologies.unwrap();
        assert!((decisions[0].contracted_energy_mwh - 1.0).abs() < 1e-6);
        assert!((decisions[1].contracted_energy_mwh - 1.0).abs() < 1e-6);
    }

    #[test]
    fn budget_infeasibility_has_no_solution_values() {
        let mut request = request();
        request.procurement_budget = Some(0.0);
        let result = optimize(&request).unwrap();
        assert_eq!(result.status, "infeasible");
        assert!(result.technologies.is_none());
        assert!(result.total_cost.is_none());
    }
}
