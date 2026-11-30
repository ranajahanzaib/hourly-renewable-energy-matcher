# Matching methodology (current implementation)

For each reporting window, eligible interval generation and consumption are summed independently. Matched energy is the minimum of the two sums; unmatched load and surplus are the positive differences. The overall matching coverage is total matched energy divided by included consumption. Procurement volume ratio is total contract generation divided by included consumption. These are distinct quantities.

The implementation offers annual, quarterly, monthly, ISO-weekly, daily, and hourly calendar windows in an IANA reporting timezone. Input timestamps are UTC instants. Spring-forward intervals are absent by calendar definition, and fall-back repeated hours remain distinct by UTC offset and instant. Duplicate UTC timestamps are rejected. Null consumption or generation excludes the whole interval and increments the exclusion count; no interpolation is performed. Negative/non-finite energy and non-positive/non-finite durations are rejected.

The current schema expects interval energy in MWh, even though duration is retained for source context. It does not yet convert power to energy, enforce source quality flags, or validate complete temporal coverage. Annual matching is an accounting comparison and does not assign credits to particular hours. An hourly result must be calculated at hourly resolution.

The demo generator is synthetic and deterministic. It is useful for exercising the calculation and interface only.
