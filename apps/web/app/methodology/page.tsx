import { BookOpen, Database, Scale, Zap } from "lucide-react";

const sections = [
  {
    title: "Matching rules",
    icon: Scale,
    body: "For each selected reporting window, the engine sums eligible renewable energy and consumption independently. Matched energy is the smaller sum; unmatched load and surplus are the positive differences. Coverage is matched energy divided by included consumption. Procurement volume ratio is total eligible generation divided by consumption and may exceed 100%.",
    detail: "Annual matching is an accounting comparison. It does not assign annual renewable credits to particular hours. Hourly coverage is calculated independently with hourly windows.",
  },
  {
    title: "Time and missing observations",
    icon: Zap,
    body: "Source timestamps are UTC instants. Calendar windows use the selected IANA reporting timezone. Repeated daylight-saving hours remain distinct; absent spring-forward hours are not synthesized. If either load or generation is missing, that interval is excluded rather than treated as zero or interpolated.",
    detail: "The current analytical contract expects interval energy in MWh. Import normalization accepts UTC hourly MWh; sub-hourly resampling and power-to-energy conversion are not implemented.",
  },
  {
    title: "Evidence and provenance",
    icon: Database,
    body: "Historical OPSD records and user imports retain source manifests, checksums, temporal coverage, observation classification, and known limitations. The demo is deterministic synthetic data and is labeled as illustrative. Regional aggregate generation is not an individual project profile or a corporate procurement contract.",
    detail: "The optional ENTSO-E adapter requires the operator's API token and an explicitly supplied area EIC. Automated tests use mocked responses; live retrieval requires an ENTSO-E account and a published area.",
  },
  {
    title: "Environmental and cost scenarios",
    icon: BookOpen,
    body: "Environmental calculations use factors explicitly entered by the user, together with their source and assessment boundary. The procurement attribution calculation is modeled and is not marginal avoided emissions, a causal claim, or certified Scope 2 reporting. Cost outputs are scenario assumptions, not market quotations.",
    detail: "No life-cycle inventory database or EcoDynElec impact-factor catalog is bundled. Do not compare factors with incompatible methods, units, geographies, or system boundaries.",
  },
];

export default function MethodologyPage() {
  return <main className="shell"><aside className="rail"><a className="brand" href="/"><span className="brand-icon"><Zap size={18}/></span><span>hourly<span className="brand-dot">.</span></span></a><div className="workspace">WORKSPACE<b>EU SYSTEMS LAB</b></div><nav><label>ANALYZE</label><a href="/">Overview</a><a href="/datasets">Data & provenance</a><a href="/atlas">Regional atlas</a><a className="active" href="/methodology">Methodology</a><a href="/settings">Settings</a></nav><div className="rail-bottom"><div className="user"><div className="avatar">EL</div><div>Energy Lab<small>Local workspace</small></div></div></div></aside><section className="content"><header><div className="crumb">ENERGY INTELLIGENCE <span>/</span> METHODOLOGY</div><div className="head-status"><span className="pulse"/> VERSIONED ANALYTICS</div></header><div className="page"><div className="eyebrow"><span className="pulse"/> SCIENTIFIC METHOD</div><div className="datasets-title"><div><h1>Methods before metrics.</h1><p className="lede">Read the rules, assumptions, and evidence limits behind this application.</p></div><a className="refresh-button" href="/api/v1/readiness" target="_blank" rel="noreferrer">API readiness ↗</a></div><div className="method-grid">{sections.map(({title,icon:Icon,body,detail},index)=><article className="panel method-card" key={title}><div className="method-card-head"><span className="method-number">0{index+1}</span><Icon size={18}/></div><h2>{title}</h2><p>{body}</p><div className="method-detail">{detail}</div></article>)}</div><article className="panel method-links"><div><div className="kicker">REFERENCE DOCUMENTS</div><h2>Implementation detail</h2></div><div className="method-link-list">{[["Matching methodology","docs/matching-methodology.md"],["Optimization formulation","docs/optimization-methodology.md"],["Battery model","docs/battery-model.md"],["Data sources","docs/data-sources.md"],["Known limitations","docs/limitations.md"]].map(([label,path])=><div key={path}><b>{label}</b><code>{path}</code></div>)}</div><p>Profile-level source lineage and limitations are available in the <a href="/datasets">dataset explorer</a>.</p></article></div></section></main>;
}
