import type { Metadata } from "next";
import "./style.css";
import "./storage.css";
import "./strategies.css";
import "./deficits.css";
import "./costs.css";
import "./impact.css";
import "./optimization.css";
import "./portfolios.css";
import "./reports.css";
import "./atlas/atlas.css";
import "./methodology/methodology.css";
import "./settings/settings.css";
export const metadata: Metadata = { title: "Hourly — Renewable Energy Intelligence", description: "Explore temporal renewable electricity matching." };
export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) { return <html lang="en"><body>{children}</body></html>; }
