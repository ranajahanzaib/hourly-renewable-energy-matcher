use chrono::{DateTime, Datelike, Offset, Timelike};
use chrono_tz::Tz;
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use thiserror::Error;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Interval {
    pub timestamp: DateTime<chrono::Utc>,
    pub duration_hours: f64,
    pub consumption_mwh: Option<f64>,
    pub renewable_mwh: Option<f64>,
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Window {
    Annual,
    Quarterly,
    Monthly,
    Weekly,
    Daily,
    Hourly,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WindowResult {
    pub window: String,
    pub consumption_mwh: f64,
    pub eligible_renewable_mwh: f64,
    pub matched_mwh: f64,
    pub unmatched_mwh: f64,
    pub surplus_mwh: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct MatchingResult {
    pub contract_generation_mwh: f64,
    pub eligible_renewable_mwh: f64,
    pub total_consumption_mwh: f64,
    pub matched_mwh: f64,
    pub unmatched_mwh: f64,
    pub surplus_mwh: f64,
    pub procurement_volume_ratio_pct: Option<f64>,
    pub matching_coverage_pct: Option<f64>,
    pub complete_intervals: usize,
    pub excluded_intervals: usize,
    pub windows: Vec<WindowResult>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BatteryConfig {
    pub capacity_mwh: f64,
    pub charge_power_mw: f64,
    pub discharge_power_mw: f64,
    pub charge_efficiency: f64,
    pub discharge_efficiency: f64,
    pub initial_soc_mwh: f64,
    pub final_soc_mwh: Option<f64>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DispatchInterval {
    pub charge_mwh: f64,
    pub discharge_mwh: f64,
    pub soc_mwh: f64,
    pub renewable_matched_mwh: f64,
    pub grid_charged_mwh: f64,
}

#[derive(Debug, Error)]
pub enum MatchError {
    #[error("invalid reporting timezone '{0}'")]
    InvalidTimezone(String),
    #[error("interval duration must be positive and finite")]
    InvalidDuration,
    #[error("energy values must be finite and non-negative")]
    InvalidEnergy,
    #[error("duplicate timestamps are not allowed")]
    DuplicateTimestamp,
    #[error("battery configuration is invalid")]
    InvalidBattery,
}

/// Greedy, renewable-only dispatch. Surplus charges the battery; deficits discharge it.
/// The dispatch charges renewable provenance first and separately records any optional grid
/// charge. This baseline has perfect knowledge of the current interval only.
pub fn dispatch_greedy(
    intervals: &[Interval],
    config: &BatteryConfig,
) -> Result<Vec<DispatchInterval>, MatchError> {
    if !config.capacity_mwh.is_finite()
        || config.capacity_mwh < 0.0
        || !config.charge_power_mw.is_finite()
        || config.charge_power_mw < 0.0
        || !config.discharge_power_mw.is_finite()
        || config.discharge_power_mw < 0.0
        || !(0.0..=1.0).contains(&config.charge_efficiency)
        || !(0.0..=1.0).contains(&config.discharge_efficiency)
        || !config.initial_soc_mwh.is_finite()
        || config.initial_soc_mwh != 0.0
    {
        return Err(MatchError::InvalidBattery);
    }
    let mut soc = config.initial_soc_mwh;
    let mut output = Vec::with_capacity(intervals.len());
    for i in intervals {
        let (Some(load), Some(generation)) = (i.consumption_mwh, i.renewable_mwh) else {
            output.push(DispatchInterval {
                charge_mwh: 0.0,
                discharge_mwh: 0.0,
                soc_mwh: soc,
                renewable_matched_mwh: 0.0,
                grid_charged_mwh: 0.0,
            });
            continue;
        };
        if !i.duration_hours.is_finite()
            || i.duration_hours <= 0.0
            || !load.is_finite()
            || !generation.is_finite()
            || load < 0.0
            || generation < 0.0
        {
            return Err(MatchError::InvalidEnergy);
        }
        let direct = load.min(generation);
        let surplus = (generation - load).max(0.0);
        let deficit = (load - generation).max(0.0);
        let charge_input = surplus
            .min(config.charge_power_mw * i.duration_hours)
            .min((config.capacity_mwh - soc) / config.charge_efficiency.max(f64::MIN_POSITIVE));
        let stored = charge_input * config.charge_efficiency;
        let discharge_output = deficit
            .min(config.discharge_power_mw * i.duration_hours)
            .min(soc * config.discharge_efficiency);
        let withdrawn = if config.discharge_efficiency > 0.0 {
            discharge_output / config.discharge_efficiency
        } else {
            0.0
        };
        soc = (soc + stored - withdrawn).clamp(0.0, config.capacity_mwh);
        output.push(DispatchInterval {
            charge_mwh: charge_input,
            discharge_mwh: discharge_output,
            soc_mwh: soc,
            renewable_matched_mwh: direct + discharge_output,
            grid_charged_mwh: 0.0,
        });
    }
    if let Some(target) = config.final_soc_mwh
        && (!target.is_finite()
            || target < 0.0
            || target > config.capacity_mwh
            || (soc - target).abs() > 1e-8)
    {
        return Err(MatchError::InvalidBattery);
    }
    Ok(output)
}

pub fn evaluate(
    intervals: &[Interval],
    window: Window,
    timezone: &str,
) -> Result<MatchingResult, MatchError> {
    let tz: Tz = timezone
        .parse()
        .map_err(|_| MatchError::InvalidTimezone(timezone.to_owned()))?;
    let mut ordered = intervals.to_vec();
    ordered.sort_by_key(|i| i.timestamp);
    for pair in ordered.windows(2) {
        if pair[0].timestamp == pair[1].timestamp {
            return Err(MatchError::DuplicateTimestamp);
        }
    }
    let mut groups: BTreeMap<String, (f64, f64, i64)> = BTreeMap::new();
    let (mut contract, mut eligible, mut load, mut excluded, mut complete) =
        (0.0, 0.0, 0.0, 0usize, 0usize);
    for i in ordered {
        if !i.duration_hours.is_finite() || i.duration_hours <= 0.0 {
            return Err(MatchError::InvalidDuration);
        }
        let (Some(l), Some(g)) = (i.consumption_mwh, i.renewable_mwh) else {
            excluded += 1;
            continue;
        };
        if !l.is_finite() || !g.is_finite() || l < 0.0 || g < 0.0 {
            return Err(MatchError::InvalidEnergy);
        }
        let local = i.timestamp.with_timezone(&tz);
        let offset_seconds = local.offset().fix().local_minus_utc();
        let offset_sign = if offset_seconds < 0 { '-' } else { '+' };
        let offset_hours = offset_seconds.unsigned_abs() / 3600;
        let offset_minutes = (offset_seconds.unsigned_abs() % 3600) / 60;
        let key = match window {
            Window::Annual => format!("{:04}", local.year()),
            Window::Quarterly => format!("{:04}-Q{}", local.year(), (local.month0() / 3) + 1),
            Window::Monthly => format!("{:04}-{:02}", local.year(), local.month()),
            Window::Weekly => {
                let iso = local.iso_week();
                format!("{:04}-W{:02}", iso.year(), iso.week())
            }
            Window::Daily => format!("{:04}-{:03}", local.year(), local.ordinal()),
            Window::Hourly => format!(
                "{:04}-{:03}T{:02}{}{:02}:{:02}@{}",
                local.year(),
                local.ordinal(),
                local.hour(),
                offset_sign,
                offset_hours,
                offset_minutes,
                i.timestamp.timestamp()
            ),
        };
        let entry = groups
            .entry(key)
            .or_insert((0.0, 0.0, i.timestamp.timestamp()));
        entry.0 += l;
        entry.1 += g;
        entry.2 = entry.2.min(i.timestamp.timestamp());
        contract += g;
        eligible += g;
        load += l;
        complete += 1;
    }
    let mut ordered_windows: Vec<_> = groups
        .into_iter()
        .map(|(key, (l, g, first_timestamp))| {
            (
                first_timestamp,
                WindowResult {
                    window: key,
                    consumption_mwh: l,
                    eligible_renewable_mwh: g,
                    matched_mwh: l.min(g),
                    unmatched_mwh: (l - g).max(0.0),
                    surplus_mwh: (g - l).max(0.0),
                },
            )
        })
        .collect();
    ordered_windows.sort_by_key(|(first_timestamp, _)| *first_timestamp);
    let windows: Vec<_> = ordered_windows
        .into_iter()
        .map(|(_, window)| window)
        .collect();
    let matched: f64 = windows.iter().map(|w| w.matched_mwh).sum();
    let unmatched: f64 = windows.iter().map(|w| w.unmatched_mwh).sum();
    let surplus: f64 = windows.iter().map(|w| w.surplus_mwh).sum();
    Ok(MatchingResult {
        contract_generation_mwh: contract,
        eligible_renewable_mwh: eligible,
        total_consumption_mwh: load,
        matched_mwh: matched,
        unmatched_mwh: unmatched,
        surplus_mwh: surplus,
        procurement_volume_ratio_pct: (load > 0.0).then_some(100.0 * contract / load),
        matching_coverage_pct: (load > 0.0).then_some(100.0 * matched / load),
        complete_intervals: complete,
        excluded_intervals: excluded,
        windows,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use chrono::TimeZone;
    fn fixture(load: &[f64], generation: &[f64]) -> Vec<Interval> {
        load.iter()
            .zip(generation)
            .enumerate()
            .map(|(n, (&l, &g))| Interval {
                timestamp: chrono::Utc.with_ymd_and_hms(2024, 1, 1, 0, 0, 0).unwrap()
                    + chrono::Duration::hours(n as i64),
                duration_hours: 1.0,
                consumption_mwh: Some(l),
                renewable_mwh: Some(g),
            })
            .collect()
    }
    #[test]
    fn whole_window_can_match_while_hours_do_not() {
        let data = fixture(&[1., 1., 1., 1.], &[0., 2., 2., 0.]);
        let annual = evaluate(&data, Window::Annual, "UTC").unwrap();
        let hourly = evaluate(&data, Window::Hourly, "UTC").unwrap();
        assert_eq!(annual.matching_coverage_pct, Some(100.));
        assert_eq!(hourly.matching_coverage_pct, Some(50.));
        assert_eq!(hourly.unmatched_mwh, 2.);
        assert_eq!(hourly.surplus_mwh, 2.);
    }
    #[test]
    fn oversupply_separates_volume_ratio_from_coverage() {
        let result = evaluate(&fixture(&[1., 1.], &[3., 3.]), Window::Hourly, "UTC").unwrap();
        assert_eq!(result.procurement_volume_ratio_pct, Some(300.));
        assert_eq!(result.matching_coverage_pct, Some(100.));
        assert_eq!(result.surplus_mwh, 4.);
    }
    #[test]
    fn missing_values_are_excluded_not_zero_filled() {
        let mut data = fixture(&[1., 1.], &[1., 1.]);
        data[1].consumption_mwh = None;
        let result = evaluate(&data, Window::Hourly, "UTC").unwrap();
        assert_eq!(result.excluded_intervals, 1);
        assert_eq!(result.total_consumption_mwh, 1.);
    }

    #[test]
    fn lossless_battery_shifts_renewable_energy_without_creating_it() {
        let data = fixture(&[1.0, 1.0], &[2.0, 0.0]);
        let config = BatteryConfig {
            capacity_mwh: 1.0,
            charge_power_mw: 2.0,
            discharge_power_mw: 2.0,
            charge_efficiency: 1.0,
            discharge_efficiency: 1.0,
            initial_soc_mwh: 0.0,
            final_soc_mwh: Some(0.0),
        };
        let result = dispatch_greedy(&data, &config).unwrap();
        assert_eq!(result[0].charge_mwh, 1.0);
        assert_eq!(result[1].discharge_mwh, 1.0);
        assert_eq!(result[1].soc_mwh, 0.0);
        assert_eq!(
            result.iter().map(|x| x.renewable_matched_mwh).sum::<f64>(),
            2.0
        );
    }

    #[test]
    fn battery_efficiency_losses_reduce_delivered_energy() {
        let data = fixture(&[1.0, 1.0], &[2.0, 0.0]);
        let config = BatteryConfig {
            capacity_mwh: 1.0,
            charge_power_mw: 2.0,
            discharge_power_mw: 2.0,
            charge_efficiency: 0.9,
            discharge_efficiency: 0.9,
            initial_soc_mwh: 0.0,
            final_soc_mwh: None,
        };
        let result = dispatch_greedy(&data, &config).unwrap();
        assert!((result[0].soc_mwh - 0.9).abs() < 1e-10);
        assert!((result[1].discharge_mwh - 0.81).abs() < 1e-10);
        assert!((result.iter().map(|x| x.renewable_matched_mwh).sum::<f64>() - 1.81).abs() < 1e-10);
    }

    #[test]
    fn autumn_clock_change_keeps_both_local_hours_distinct() {
        let mut data = fixture(&[1.0, 1.0], &[1.0, 0.0]);
        data[0].timestamp = chrono::Utc.with_ymd_and_hms(2024, 10, 27, 0, 0, 0).unwrap();
        data[1].timestamp = chrono::Utc.with_ymd_and_hms(2024, 10, 27, 1, 0, 0).unwrap();
        let result = evaluate(&data, Window::Hourly, "Europe/Berlin").unwrap();
        assert_eq!(result.windows.len(), 2);
        assert!(result.windows[0].window.starts_with("2024-301T02+02:00@"));
        assert!(result.windows[1].window.starts_with("2024-301T02+01:00@"));
    }
}
