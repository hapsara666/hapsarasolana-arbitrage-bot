use orca_whirlpools_core::{
    swap_quote_by_input_token, AdaptiveFeeConstantsFacade, AdaptiveFeeVariablesFacade,
    OracleFacade, TickArrayFacade, TickArrays, TickFacade, WhirlpoolFacade,
    WhirlpoolRewardInfoFacade,
};
use serde::Deserialize;
use std::io::{self, Read};

#[derive(Deserialize)]
struct Input {
    pool: PoolInput,
    tick_arrays: Vec<TickArrayInput>,
    #[serde(default)]
    oracle: Option<OracleInput>,
    quote: QuoteInput,
    #[serde(default)]
    transfer_fee_a: Option<serde_json::Value>,
    #[serde(default)]
    transfer_fee_b: Option<serde_json::Value>,
    #[serde(default)]
    simulation_only: Option<bool>,
}
#[derive(Deserialize)]
struct PoolInput {
    fee_tier_index_seed: u16, tick_spacing: u16, fee_rate: u16,
    protocol_fee_rate: u16, liquidity: u128, sqrt_price: u128,
    tick_current_index: i32, fee_growth_global_a: u128,
    fee_growth_global_b: u128, reward_last_updated_timestamp: u64,
    reward_infos: Vec<RewardInput>,
}
#[derive(Deserialize)]
struct RewardInput { emissions_per_second_x64: u128, growth_global_x64: u128 }
#[derive(Deserialize)]
struct TickArrayInput { start_tick_index: i32, ticks: Vec<TickInput> }
#[derive(Deserialize)]
struct TickInput {
    initialized: bool, liquidity_net: i128, liquidity_gross: u128,
    fee_growth_outside_a: u128, fee_growth_outside_b: u128,
    reward_growths_outside: Vec<u128>,
}
#[derive(Deserialize)]
struct OracleInput {
    trade_enable_timestamp: u64,
    adaptive_fee_constants: AdaptiveConstantsInput,
    adaptive_fee_variables: AdaptiveVariablesInput,
}
#[derive(Deserialize)]
struct AdaptiveConstantsInput {
    filter_period: u16, decay_period: u16, reduction_factor: u16,
    adaptive_fee_control_factor: u32, max_volatility_accumulator: u32,
    tick_group_size: u16, major_swap_threshold_ticks: u16,
}
#[derive(Deserialize)]
struct AdaptiveVariablesInput {
    last_reference_update_timestamp: u64, last_major_swap_timestamp: u64,
    volatility_reference: u32, tick_group_index_reference: i32,
    volatility_accumulator: u32,
}
#[derive(Deserialize)]
struct QuoteInput {
    token_in_raw: u64, specified_token_a: bool,
    slippage_tolerance_bps: u16, timestamp_unix: u64,
}

fn run(input: Input) -> Result<serde_json::Value, String> {
    if input.simulation_only == Some(false) {
        return Err("Only simulation_only=true is accepted".into());
    }
    if input.transfer_fee_a.is_some() || input.transfer_fee_b.is_some() {
        return Err("Token transfer-fee extensions are not supported by this bridge".into());
    }
    if input.tick_arrays.is_empty() || input.tick_arrays.len() > 6 {
        return Err("One to six validated tick arrays are required".into());
    }
    if input.pool.reward_infos.len() != 3 {
        return Err("Whirlpool pool must contain exactly three reward entries".into());
    }
    if input.quote.token_in_raw == 0 || input.quote.slippage_tolerance_bps > 10_000 {
        return Err("Input amount must be positive and slippage must be <= 10000 bps".into());
    }
    let pool = input.pool;
    let whirlpool = WhirlpoolFacade {
        fee_tier_index_seed: pool.fee_tier_index_seed.to_le_bytes(),
        tick_spacing: pool.tick_spacing, fee_rate: pool.fee_rate,
        protocol_fee_rate: pool.protocol_fee_rate, liquidity: pool.liquidity,
        sqrt_price: pool.sqrt_price, tick_current_index: pool.tick_current_index,
        fee_growth_global_a: pool.fee_growth_global_a,
        fee_growth_global_b: pool.fee_growth_global_b,
        reward_last_updated_timestamp: pool.reward_last_updated_timestamp,
        reward_infos: pool.reward_infos.into_iter().map(|r| WhirlpoolRewardInfoFacade {
            emissions_per_second_x64: r.emissions_per_second_x64,
            growth_global_x64: r.growth_global_x64,
        }).collect::<Vec<_>>().try_into().map_err(|_| "Invalid reward array".to_string())?,
    };
    let arrays: Vec<TickArrayFacade> = input.tick_arrays.into_iter().map(|a| {
        if a.ticks.len() != 88 { return Err("Each tick array must contain exactly 88 ticks".to_string()); }
        let ticks: Vec<TickFacade> = a.ticks.into_iter().map(|t| {
            if t.reward_growths_outside.len() != 3 { return Err("Each tick must contain three reward growth values".to_string()); }
            Ok(TickFacade {
                initialized: t.initialized, liquidity_net: t.liquidity_net,
                liquidity_gross: t.liquidity_gross,
                fee_growth_outside_a: t.fee_growth_outside_a,
                fee_growth_outside_b: t.fee_growth_outside_b,
                reward_growths_outside: t.reward_growths_outside.try_into()
                    .map_err(|_| "Invalid tick reward array".to_string())?,
            })
        }).collect::<Result<Vec<_>, String>>()?;
        Ok(TickArrayFacade {
            start_tick_index: a.start_tick_index,
            ticks: ticks.try_into().map_err(|_| "Invalid tick array".to_string())?,
        })
    }).collect::<Result<Vec<_>, String>>()?;
    let tick_arrays = match arrays.len() {
        1 => TickArrays::One(arrays[0]),
        2 => TickArrays::Two(arrays[0], arrays[1]),
        3 => TickArrays::Three(arrays[0], arrays[1], arrays[2]),
        4 => TickArrays::Four(arrays[0], arrays[1], arrays[2], arrays[3]),
        5 => TickArrays::Five(arrays[0], arrays[1], arrays[2], arrays[3], arrays[4]),
        6 => TickArrays::Six(arrays[0], arrays[1], arrays[2], arrays[3], arrays[4], arrays[5]),
        _ => return Err("Invalid tick-array count".into()),
    };
    let oracle = input.oracle.map(|o| OracleFacade {
        trade_enable_timestamp: o.trade_enable_timestamp,
        adaptive_fee_constants: AdaptiveFeeConstantsFacade {
            filter_period: o.adaptive_fee_constants.filter_period,
            decay_period: o.adaptive_fee_constants.decay_period,
            reduction_factor: o.adaptive_fee_constants.reduction_factor,
            adaptive_fee_control_factor: o.adaptive_fee_constants.adaptive_fee_control_factor,
            max_volatility_accumulator: o.adaptive_fee_constants.max_volatility_accumulator,
            tick_group_size: o.adaptive_fee_constants.tick_group_size,
            major_swap_threshold_ticks: o.adaptive_fee_constants.major_swap_threshold_ticks,
        },
        adaptive_fee_variables: AdaptiveFeeVariablesFacade {
            last_reference_update_timestamp: o.adaptive_fee_variables.last_reference_update_timestamp,
            last_major_swap_timestamp: o.adaptive_fee_variables.last_major_swap_timestamp,
            volatility_reference: o.adaptive_fee_variables.volatility_reference,
            tick_group_index_reference: o.adaptive_fee_variables.tick_group_index_reference,
            volatility_accumulator: o.adaptive_fee_variables.volatility_accumulator,
        },
    });
    if whirlpool.is_initialized_with_adaptive_fee() && oracle.is_none() {
        return Err("Adaptive-fee pool requires its validated Oracle state".into());
    }
    let q = input.quote;
    let result = swap_quote_by_input_token(
        q.token_in_raw, q.specified_token_a, q.slippage_tolerance_bps,
        whirlpool, oracle, tick_arrays, q.timestamp_unix, None, None,
    ).map_err(|e| format!("Orca core quote rejected input: {:?}", e))?;
    Ok(serde_json::json!({
        "status": "ORCA_CORE_EXACT_IN_QUOTE",
        "token_in_raw": result.token_in,
        "estimated_output_raw": result.token_est_out,
        "minimum_output_raw": result.token_min_out,
        "trade_fee_raw": result.trade_fee,
        "trade_fee_rate_min": result.trade_fee_rate_min,
        "trade_fee_rate_max": result.trade_fee_rate_max,
        "simulation_only": true,
        "transactions_sent": false,
        "transfer_fee_extensions_supported": false
    }))
}

fn main() {
    let mut raw = String::new();
    if let Err(e) = io::stdin().read_to_string(&mut raw) {
        eprintln!("stdin read failed: {e}"); std::process::exit(2);
    }
    let response = std::panic::catch_unwind(|| {
        let input: Input = serde_json::from_str(&raw).map_err(|e| format!("Invalid JSON input: {e}"))?;
        run(input)
    });
    match response {
        Ok(Ok(value)) => println!("{}", value),
        Ok(Err(error)) => { println!("{}", serde_json::json!({"status":"QUOTE_REJECTED","error":error,"simulation_only":true,"transactions_sent":false})); std::process::exit(1); },
        Err(_) => { println!("{}", serde_json::json!({"status":"QUOTE_REJECTED","error":"Core quote panicked; input rejected","simulation_only":true,"transactions_sent":false})); std::process::exit(1); }
    }
}
