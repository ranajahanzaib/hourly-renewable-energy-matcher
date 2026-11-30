use hourly_matching_engine::{BatteryConfig, Interval, Window, dispatch_greedy, evaluate};
use hourly_optimization_engine::{OptimizationRequest, optimize};
use serde::Deserialize;
use std::io::{self, Read};

#[derive(Deserialize)]
struct Request {
    contract: String,
    window: Window,
    #[serde(default = "utc")]
    reporting_timezone: String,
    #[serde(default)]
    battery: Option<BatteryConfig>,
    intervals: Vec<Interval>,
}
fn utc() -> String {
    "UTC".into()
}
fn main() {
    let mut input = String::new();
    if let Err(e) = io::stdin().read_to_string(&mut input) {
        eprintln!("could not read input: {e}");
        std::process::exit(2);
    }
    let response = (|| -> Result<_, Box<dyn std::error::Error>> {
        let raw: serde_json::Value = serde_json::from_str(&input)?;
        if raw.get("contract").and_then(serde_json::Value::as_str)
            == Some("hourly.energy.optimization.v1")
        {
            let request: OptimizationRequest = serde_json::from_value(raw.clone())?;
            if let Some(targets) = raw
                .get("frontier_targets_pct")
                .and_then(serde_json::Value::as_array)
            {
                let mut frontier = Vec::with_capacity(targets.len());
                for target in targets {
                    let Some(target) = target.as_f64() else {
                        return Err("frontier targets must be numeric percentages".into());
                    };
                    let mut scenario = request.clone();
                    scenario.matching_target_pct = Some(target);
                    frontier.push(optimize(&scenario)?);
                }
                let selected = optimize(&request)?;
                return Ok(serde_json::json!({"selected": selected, "pareto_frontier": frontier}));
            }
            return Ok(serde_json::to_value(optimize(&request)?)?);
        }
        let request: Request = serde_json::from_str(&input)?;
        if request.contract != "hourly.energy.matching.v1" {
            return Err("unsupported contract; expected hourly.energy.matching.v1".into());
        }
        let mut result = serde_json::to_value(evaluate(
            &request.intervals,
            request.window,
            &request.reporting_timezone,
        )?)?;
        if let Some(config) = request.battery {
            let dispatch = dispatch_greedy(&request.intervals, &config)?;
            let mut consumption = 0.0;
            let mut matched = 0.0;
            let mut charge_input = 0.0;
            let mut discharge_output = 0.0;
            for (interval, flow) in request.intervals.iter().zip(&dispatch) {
                if let Some(load) = interval.consumption_mwh {
                    consumption += load;
                    matched += flow.renewable_matched_mwh.min(load);
                }
                charge_input += flow.charge_mwh;
                discharge_output += flow.discharge_mwh;
            }
            let stored_energy = dispatch.last().map_or(0.0, |flow| flow.soc_mwh);
            result["storage"] = serde_json::json!({
                "dispatch": dispatch,
                "matched_mwh": matched,
                "unmatched_mwh": (consumption - matched).max(0.0),
                "matching_coverage_pct": (consumption > 0.0).then_some(100.0 * matched / consumption),
                "charge_input_mwh": charge_input,
                "discharge_output_mwh": discharge_output,
                "final_state_of_charge_mwh": stored_energy,
                "storage_losses_mwh": charge_input - stored_energy - discharge_output,
                "dispatch_method": "greedy_renewable_only_ex_post"
            });
        }
        Ok(result)
    })();
    match response {
        Ok(value) => println!("{}", serde_json::to_string(&value).unwrap()),
        Err(e) => {
            eprintln!("{e}");
            std::process::exit(2);
        }
    }
}
