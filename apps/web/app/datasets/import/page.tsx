"use client";

import { useState } from "react";
import { ArrowLeft, Database, Upload, Zap } from "lucide-react";
import "./import.css";

const API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export default function DatasetImportPage() {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [datasetId, setDatasetId] = useState("");

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setMessage("");
    setDatasetId("");
    const form = new FormData(event.currentTarget);
    const file = form.get("file");
    if (!(file instanceof File) || !file.size) {
      setMessage("Choose a CSV or Parquet file first.");
      setBusy(false);
      return;
    }
    const headers = new Headers({
      "Content-Type": file.name.toLowerCase().endsWith(".csv") ? "text/csv" : "application/vnd.apache.parquet",
      "X-Upload-Filename": file.name,
      "X-Source-Name": String(form.get("source_name") ?? ""),
      "X-Source-Version": String(form.get("source_version") ?? ""),
      "X-Source-License": String(form.get("source_license") ?? ""),
      "X-Source-URL": String(form.get("source_url") ?? ""),
      "X-Region-ID": String(form.get("region_id") ?? ""),
      "X-Observation-Type": String(form.get("observation_type") ?? "observed"),
    });
    try {
      const response = await fetch(`${API}/api/v1/datasets/import`, { method: "POST", headers, body: file });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail ?? `Import failed (${response.status}).`);
      setDatasetId(result.dataset_id);
      setMessage(`Imported ${result.record_count.toLocaleString()} canonical records.`);
    } catch (cause) {
      setMessage(cause instanceof Error ? cause.message : "Import failed.");
    } finally {
      setBusy(false);
    }
  }

  return <main className="shell">
    <aside className="rail"><a className="brand" href="/"><span className="brand-icon"><Zap size={18}/></span><span>hourly<span className="brand-dot">.</span></span></a><div className="workspace">WORKSPACE<b>EU SYSTEMS LAB</b></div><nav><label>ANALYZE</label><a href="/"><ArrowLeft/>Overview</a><a className="active" href="/datasets"><Database/>Data & provenance</a></nav><div className="rail-bottom"><div className="user"><div className="avatar">EL</div><div>Energy Lab<small>Local workspace</small></div></div></div></aside>
    <section className="content"><header><div className="crumb">ENERGY INTELLIGENCE <span>/</span> IMPORT PROFILE</div><div className="head-status"><span className="pulse"/> LOCAL REGISTRY</div></header>
      <div className="page datasets-page"><div className="eyebrow"><span className="pulse"/> USER-SUPPLIED DATA</div><div className="datasets-title"><div><h1>Bring a profile into the lab.</h1><p className="lede">Import hourly electricity data with traceable source details and explicit missing values.</p></div><a className="refresh-button" href="/datasets"><ArrowLeft size={14}/> Dataset registry</a></div>
        <form className="panel import-form" onSubmit={submit}>
          <label className="import-file">Profile file<input required name="file" type="file" accept=".csv,.parquet"/><small>CSV or Parquet, up to 50 MiB. CSV timestamps must be ISO-8601 UTC; energy values are hourly MWh.</small></label>
          <div className="import-fields">
            <label>Source name<input required name="source_name" maxLength={300}/></label><label>Region ID<input required name="region_id" pattern="[A-Za-z0-9_-]{1,80}" placeholder="DE-LU"/></label>
            <label>Release / version<input required name="source_version" maxLength={300}/></label><label>Classification<select name="observation_type"><option value="observed">Observed</option><option value="estimated">Estimated</option><option value="modeled">Modeled</option><option value="synthetic">Synthetic</option></select></label>
            <label>License / reuse note<input required name="source_license" maxLength={300} placeholder="License or rights statement"/></label><label>Source URL<input name="source_url" type="url" maxLength={1000} placeholder="https://… (optional)"/></label>
          </div>
          <div className="dataset-empty import-schema"><b>Accepted CSV columns</b><code>timestamp_utc, consumption_mwh, solar_generation_mwh, wind_onshore_generation_mwh</code><span>Alternatively upload canonical long-form Parquet with timestamp_utc, interval_duration_hours, region_id, asset_id, technology, metric, value, unit, source_id, quality_flag, and observation_type. Only UTC one-hour MWh data is accepted; gaps stay missing.</span></div>
          <button className="refresh-button" type="submit" disabled={busy}><Upload size={15}/>{busy ? "Importing…" : "Import to local workspace"}</button>
          {message && <div className="dataset-error" role="status">{message}{datasetId && <> <a href={`/datasets?dataset_id=${encodeURIComponent(datasetId)}`}>Inspect provenance</a> · <a href={`/optimization?dataset_id=${encodeURIComponent(datasetId)}`}>Analyze</a></>}</div>}
          <small className="import-note">Uploads are stored locally in this workspace. Source identity, classification, and reuse rights are supplied by you and are not independently verified.</small>
        </form>
      </div>
    </section>
  </main>;
}
