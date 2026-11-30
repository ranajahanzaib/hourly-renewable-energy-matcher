"use client";

import { FormEvent, useEffect, useMemo, useState } from "react";
import { ArrowLeft, Database, Zap } from "lucide-react";

const API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
type Dataset = { dataset_id:string; source_name:string; region_id:string; source_version:string; observation_type:string };
type Flow = { charge_mwh:number; discharge_mwh:number; soc_mwh:number; renewable_matched_mwh:number };
type StorageResult = { matched_mwh:number; unmatched_mwh:number; matching_coverage_pct:number|null; charge_input_mwh:number; discharge_output_mwh:number; final_state_of_charge_mwh:number; storage_losses_mwh:number; dispatch_method:string; dispatch:Flow[] };
type Result = { storage:StorageResult; dataset:{source_name:string;observation_type:string;region_id:string}; };

export default function StoragePage() {
  const [datasets,setDatasets]=useState<Dataset[]>([]);
  const [datasetId,setDatasetId]=useState("demo");
  const [capacity,setCapacity]=useState("48");
  const [chargePower,setChargePower]=useState("12");
  const [dischargePower,setDischargePower]=useState("12");
  const [efficiency,setEfficiency]=useState("0.9");
  const [result,setResult]=useState<Result|null>(null);
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState("");
  useEffect(()=>{fetch(`${API}/api/v1/datasets`).then(r=>r.ok?r.json():[]).then(setDatasets).catch(()=>setDatasets([]))},[]);
  async function run(event:FormEvent) {
    event.preventDefault();setBusy(true);setError("");
    try {
      const response=await fetch(`${API}/api/v1/matching/evaluate`,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({window:"hourly",reporting_timezone:"Europe/Berlin",...(datasetId!=="demo"?{dataset_id:datasetId}:{}),battery:{capacity_mwh:Number(capacity),charge_power_mw:Number(chargePower),discharge_power_mw:Number(dischargePower),charge_efficiency:Number(efficiency),discharge_efficiency:Number(efficiency),initial_soc_mwh:0}})});
      if(!response.ok)throw new Error((await response.text()).slice(0,300));
      setResult(await response.json());
    } catch(cause) { setError(cause instanceof Error?cause.message:"Storage calculation failed."); }
    finally { setBusy(false); }
  }
  const bars=useMemo(()=>{
    const flows=result?.storage.dispatch??[];if(!flows.length)return [];
    const block=Math.ceil(flows.length/180),out:number[]=[];
    for(let i=0;i<flows.length;i+=block)out.push(Math.max(...flows.slice(i,i+block).map(f=>f.soc_mwh)));
    return out;
  },[result]);
  return <main className="shell">
    <aside className="rail"><a className="brand" href="/"><span className="brand-icon"><Zap size={18}/></span><span>hourly<span className="brand-dot">.</span></span></a><div className="workspace">WORKSPACE<b>EU SYSTEMS LAB</b></div><nav><label>ANALYZE</label><a href="/"><ArrowLeft/>Overview</a><a href="/datasets"><Database/>Data & provenance</a><a className="active" href="/storage">Battery dispatch</a></nav><div className="rail-bottom"><div className="user"><div className="avatar">EL</div><div>Energy Lab<small>Local workspace</small></div></div></div></aside>
    <section className="content"><header><div className="crumb">ENERGY INTELLIGENCE <span>/</span> BATTERY DISPATCH</div><div className="head-status"><span className="pulse"/> EX-POST SCENARIO</div></header>
      <div className="page storage-page"><div className="eyebrow"><span className="pulse"/> STORAGE SIMULATOR</div><div className="datasets-title"><div><h1>Shift renewable surplus.</h1><p className="lede">Run a transparent greedy dispatch against the selected hourly profile.</p></div></div>
        <div className="notice"><span className="notice-icon">ⓘ</span><div><b>Baseline dispatch with perfect current-interval observation</b><span>Renewable-only charging, zero initial state of charge, and no degradation or self-discharge. Regional generation is treated as scenario-eligible supply; this does not establish contract or geographic eligibility.</span></div></div>
        <div className="storage-layout"><form className="panel storage-controls" onSubmit={run}><div className="kicker">SCENARIO INPUTS</div><h2>Battery configuration</h2><label>Energy capacity<input type="number" min="0" step="any" value={capacity} onChange={e=>setCapacity(e.target.value)} required/><small>MWh</small></label><label>Maximum charge power<input type="number" min="0" step="any" value={chargePower} onChange={e=>setChargePower(e.target.value)} required/><small>MW</small></label><label>Maximum discharge power<input type="number" min="0" step="any" value={dischargePower} onChange={e=>setDischargePower(e.target.value)} required/><small>MW</small></label><label>Charge and discharge efficiency<input type="number" min="0.01" max="1" step="0.01" value={efficiency} onChange={e=>setEfficiency(e.target.value)} required/><small>fraction</small></label><label>Energy profile<select value={datasetId} onChange={e=>setDatasetId(e.target.value)}><option value="demo">Synthetic illustrative · 2024</option>{datasets.map(d=><option key={d.dataset_id} value={d.dataset_id}>{d.region_id} · {d.source_version} · {d.observation_type}</option>)}</select></label><button className="storage-run" type="submit" disabled={busy}>{busy?"Calculating…":"Calculate dispatch"}</button>{error&&<p className="dataset-error" role="alert">{error}</p>}</form>
          <section className="storage-results">{!result?<div className="dataset-empty"><Zap size={22}/><b>Ready to simulate.</b><span>Choose a battery and profile, then calculate the dispatch using the Rust engine.</span></div>:<><div className="metrics storage-metrics"><article className="metric hero-metric"><div className="metric-label">HOURLY MATCHING WITH STORAGE</div><div className="metric-value">{result.storage.matching_coverage_pct?.toFixed(1)??"—"}<small>%</small></div><div className="metric-foot">Matched load after storage discharge</div></article><article className="metric"><div className="metric-label">UNMATCHED LOAD</div><div className="metric-value">{result.storage.unmatched_mwh.toLocaleString(undefined,{maximumFractionDigits:0})}<small> MWh</small></div><div className="metric-foot">Residual electricity requirement</div></article><article className="metric"><div className="metric-label">STORAGE LOSSES</div><div className="metric-value">{result.storage.storage_losses_mwh.toLocaleString(undefined,{maximumFractionDigits:0})}<small> MWh</small></div><div className="metric-foot">Charge and discharge conversion losses</div></article></div><article className="panel soc-panel"><div className="panel-top"><div><div className="kicker">STATE OF CHARGE</div><h3>Stored renewable energy across the year</h3></div><span>Hourly input · grouped for display</span></div><div className="soc-chart" role="img" aria-label="Battery state of charge through the selected dataset">{bars.map((v,i)=><i key={i} style={{height:`${Math.max(1,Math.min(100,v/Math.max(Number(capacity),0.001)*100))}%`}}/>)}</div><div className="chart-caption"><span>Peak shown per display block · underlying dispatch remains hourly</span><span>Final SOC: {result.storage.final_state_of_charge_mwh.toFixed(2)} MWh</span></div></article><article className="panel storage-summary"><div className="kicker">DISPATCH SUMMARY</div><div><span>Renewable energy charged</span><b>{result.storage.charge_input_mwh.toLocaleString(undefined,{maximumFractionDigits:1})} MWh</b></div><div><span>Storage discharge</span><b>{result.storage.discharge_output_mwh.toLocaleString(undefined,{maximumFractionDigits:1})} MWh</b></div><div><span>Profile</span><b>{result.dataset.source_name} · {result.dataset.region_id} ({result.dataset.observation_type})</b></div><small>Method: {result.storage.dispatch_method.replaceAll("_"," ")}. Grid-charged energy is disabled.</small></article></>}</section></div>
      </div>
    </section>
  </main>;
}
