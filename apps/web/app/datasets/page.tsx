"use client";

import { useEffect, useState } from "react";
import { ArrowLeft, ArrowUpRight, Database, RefreshCw, ShieldCheck, Zap } from "lucide-react";

const API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
type Dataset = {
  dataset_id: string;
  source_name: string;
  source_version: string;
  region_id: string;
  temporal_coverage_start_utc: string | null;
  temporal_coverage_end_utc: string | null;
  observation_type: string;
  record_count: number;
  missing_value_percentage: number;
};
type Detail = {
  manifest: Dataset & {
    source_url: string;
    source_license: string;
    retrieved_at_utc: string;
    original_resolution_minutes: number;
    processing_method: string;
    sha256: string;
    known_limitations: string[];
  };
  parquet_artifact: string | null;
  columns: string[];
  quality_flag_counts: Record<string, number>;
  sample_rows: Record<string, unknown>[];
};

export default function DatasetsPage() {
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [selected, setSelected] = useState<Detail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  async function loadInventory(preferredId?: string) {
    setLoading(true);
    setError("");
    try {
      const response = await fetch(`${API}/api/v1/datasets`);
      if (!response.ok) throw new Error(`Dataset registry returned ${response.status}.`);
      const inventory: Dataset[] = await response.json();
      setDatasets(inventory);
      const next = inventory.find((item) => item.dataset_id === preferredId) ?? inventory[0];
      if (next) {
        const detailResponse = await fetch(`${API}/api/v1/datasets/${encodeURIComponent(next.dataset_id)}`);
        if (!detailResponse.ok) throw new Error(`Dataset details returned ${detailResponse.status}.`);
        setSelected(await detailResponse.json());
      } else {
        setSelected(null);
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not load dataset provenance.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    const preferredId = new URLSearchParams(window.location.search).get("dataset_id") ?? undefined;
    void loadInventory(preferredId);
  }, []);

  async function selectDataset(dataset: Dataset) {
    setLoading(true);
    setError("");
    try {
      const response = await fetch(`${API}/api/v1/datasets/${encodeURIComponent(dataset.dataset_id)}`);
      if (!response.ok) throw new Error(`Dataset details returned ${response.status}.`);
      setSelected(await response.json());
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not load dataset details.");
    } finally {
      setLoading(false);
    }
  }

  const manifest = selected?.manifest;
  return (
    <main className="shell">
      <aside className="rail">
        <a className="brand" href="/"><span className="brand-icon"><Zap size={18}/></span><span>hourly<span className="brand-dot">.</span></span></a>
        <div className="workspace">WORKSPACE<b>EU SYSTEMS LAB</b></div>
        <nav><label>ANALYZE</label><a href="/"><ArrowLeft/>Overview</a><a className="active" href="/datasets"><Database/>Data & provenance</a><a href="/strategies"><Database/>Strategy comparison</a><a href="/storage"><Zap/>Battery dispatch</a></nav>
        <div className="rail-bottom"><div className="user"><div className="avatar">EL</div><div>Energy Lab<small>Local workspace</small></div></div></div>
      </aside>
      <section className="content">
        <header><div className="crumb">ENERGY INTELLIGENCE <span>/</span> DATA & PROVENANCE</div><div className="head-status"><span className="pulse"/> LOCAL REGISTRY</div></header>
        <div className="page datasets-page">
          <div className="eyebrow"><span className="pulse"/> DATA OBSERVATORY</div>
          <div className="datasets-title"><div><h1>Know what’s in the data.</h1><p className="lede">Inspect source lineage, temporal coverage, quality flags, and the records behind a profile.</p></div><div style={{display:"flex",gap:10}}><a className="refresh-button" href="/datasets/import"><Database size={14}/> Import profile</a><button className="refresh-button" onClick={() => void loadInventory(selected?.manifest.dataset_id)}><RefreshCw size={14}/> Refresh registry</button></div></div>
          {error && <div className="dataset-error" role="alert">{error}</div>}
          {loading && !selected && <div className="dataset-empty">Reading local dataset manifests…</div>}
          {!loading && !datasets.length && !error && <div className="dataset-empty"><Database size={22}/><b>No processed datasets yet.</b><span>Run <code>make demo</code> to generate the synthetic demonstration dataset, or <code>make ingest</code> to import the pinned OPSD historical release.</span></div>}
          {!!datasets.length && <div className="dataset-layout">
            <section className="dataset-list panel">
              <div className="dataset-list-head"><div><div className="kicker">INVENTORY</div><h2>{datasets.length} dataset{datasets.length === 1 ? "" : "s"}</h2></div><span>{datasets.filter((item) => item.observation_type === "observed").length} observed</span></div>
              {datasets.map((item) => <button className={`dataset-item ${selected?.manifest.dataset_id === item.dataset_id ? "selected" : ""}`} key={item.dataset_id} onClick={() => void selectDataset(item)}>
                <span className={`type-mark ${item.observation_type}`}><Database size={15}/></span><span className="dataset-item-copy"><b>{item.source_name}</b><small>{item.region_id} · {item.source_version} · {item.observation_type}</small></span><ArrowUpRight size={14}/>
              </button>)}
            </section>
            {manifest && <section className="dataset-detail">
              <article className="dataset-summary panel"><div className="dataset-summary-top"><div><div className="kicker">SOURCE PROFILE</div><h2>{manifest.source_name}</h2><p>{manifest.dataset_id}</p></div><span className={`classification ${manifest.observation_type}`}><i/> {manifest.observation_type}</span></div>
                <div className="dataset-stats"><div><small>REGION</small><b>{manifest.region_id}</b></div><div><small>RECORDS</small><b>{manifest.record_count.toLocaleString()}</b></div><div><small>RESOLUTION</small><b>{manifest.original_resolution_minutes} min</b></div><div><small>MISSING VALUES</small><b>{manifest.missing_value_percentage.toFixed(2)}%</b></div></div>
                <div className="coverage-line"><span>Coverage period</span><b>{manifest.temporal_coverage_start_utc ? new Date(manifest.temporal_coverage_start_utc).toISOString().slice(0,10) : "—"} — {manifest.temporal_coverage_end_utc ? new Date(manifest.temporal_coverage_end_utc).toISOString().slice(0,10) : "—"}</b></div>
              </article>
              <article className="dataset-provenance panel"><div className="panel-top"><div><div className="kicker">PROVENANCE & METHOD</div><h3>Trace every transformation.</h3></div><ShieldCheck size={19}/></div><p>{manifest.processing_method}</p><div className="provenance-pairs"><div><small>RELEASE</small><b>{manifest.source_version}</b></div><div><small>RETRIEVED</small><b>{new Date(manifest.retrieved_at_utc).toLocaleString()}</b></div><div className="wide"><small>LICENSE / REUSE NOTE</small><b>{manifest.source_license}</b></div><div className="wide"><small>SHA-256</small><code>{manifest.sha256}</code></div></div>{manifest.source_url.startsWith("https://") ? <a className="source-link" href={manifest.source_url} target="_blank" rel="noreferrer">Source documentation <ArrowUpRight size={14}/></a> : <span className="source-link">Source: {manifest.source_url.replace("repository://", "")}</span>}</article>
              <article className="quality-panel panel"><div className="panel-top"><div><div className="kicker">QUALITY FLAGS</div><h3>Intervals kept explicit</h3></div></div><div className="quality-flags">{Object.entries(selected.quality_flag_counts).map(([flag,count])=><div key={flag}><span>{flag.replaceAll("_", " ")}</span><b>{count.toLocaleString()}</b></div>)}{!Object.keys(selected.quality_flag_counts).length && <span>No row-level quality flags recorded.</span>}</div><ul>{manifest.known_limitations.map((limitation) => <li key={limitation}>{limitation}</li>)}</ul></article>
              <article className="sample-panel panel"><div className="panel-top"><div><div className="kicker">SOURCE ROW SAMPLE</div><h3>First {selected.sample_rows.length} records</h3></div><span>Canonical schema · v1</span></div><div className="sample-scroll"><table><thead><tr>{selected.columns.slice(0,8).map((column) => <th key={column}>{column}</th>)}</tr></thead><tbody>{selected.sample_rows.map((row,index)=><tr key={index}>{selected.columns.slice(0,8).map((column) => <td key={column}>{row[column] == null ? "—" : String(row[column])}</td>)}</tr>)}</tbody></table></div></article>
            </section>}
          </div>}
        </div>
      </section>
    </main>
  );
}
