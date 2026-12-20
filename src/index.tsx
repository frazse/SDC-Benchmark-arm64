import { ButtonItem, Field, PanelSection, PanelSectionRow, staticClasses } from "@decky/ui";
import { callable, definePlugin } from "@decky/api";
import { createElement as h, useState, useEffect } from "react";
import { FaChartLine } from "react-icons/fa";

type Status = { is_running: boolean; status: string; countdown: number; elapsed: number;
  sample_count: number; game_name: string; last_csv: string; last_png: string; error: string };
type Result = { status: string; message?: string; data_url?: string };
const startBenchmark = callable<[number, string], Result>("start_benchmark");
const stopBenchmark = callable<[], Result>("stop_benchmark");
const getStatus = callable<[], Status>("get_status");
const getPreview = callable<[], Result>("get_last_png_preview");
function Content() {
  const [status, setStatus] = useState<Status | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState("");
  useEffect(() => {
    let active = true;
    let pending = false;
    async function refresh() {
      if (pending) return;
      pending = true;
      try {
        const next = await getStatus();
        if (active) setStatus(next);
      } catch (e) {
        if (active) setError(String(e));
      } finally { pending = false; }
    }
    void refresh();
    const timer = setInterval(refresh, 1000);
    return () => { active = false; clearInterval(timer); };
  }, []);
  const running = Boolean(status?.is_running);
  const finalizing = ["Stopping", "Finalizing", "Finished", "Error"].includes(status?.status ?? "");
  async function toggle() {
    setBusy(true);
    setError("");
    setPreview("");
    try {
      const result = running ? await stopBenchmark() : await startBenchmark(0, "en");
      if (result?.status === "error") setError(result.message || "Unable to start recording");
      setStatus(await getStatus());
    } catch (e) { setError(String(e)); }
    finally { setBusy(false); }
  }
  async function showReport() {
    setBusy(true);
    setError("");
    try {
      const result = await getPreview();
      if (result.status === "success" && result.data_url) setPreview(result.data_url);
      else setError(result.message || "No report available");
    } catch (e) { setError(String(e)); }
    finally { setBusy(false); }
  }
  let detail = status?.status ?? "Connecting…";
  if (status?.status === "Countdown") detail = "Return to game: " + status.countdown + "s";
  if (status?.status === "Running") detail = "Recording • " + status.elapsed + "s • " + status.sample_count + " frames";
  if (status?.status === "Finalizing") detail = "Saving and generating report…";
  if (status?.status === "Finished") detail = "Saved " + status.sample_count + " frames";
  return h(PanelSection, {title:"Benchmark"},
    h(PanelSectionRow, null, h(Field, {label:"Status", childrenLayout:"below"}, detail)),
    status?.game_name ? h(PanelSectionRow, null, h(Field, {label:"Game", childrenLayout:"below"}, status.game_name)) : null,
    h(PanelSectionRow, null, h(ButtonItem, {layout:"below", disabled:!status || busy || (running && finalizing), onClick:toggle},
      running ? "Stop and save" : "Start recording (5s delay)")),
    status?.error || error ? h(PanelSectionRow, null, h(Field, {label:"Error",childrenLayout:"below"}, status?.error || error)) : null,
    !running && status?.last_png ? h(PanelSectionRow, null, h(ButtonItem, {layout:"below", disabled:busy, onClick:preview ? () => setPreview("") : showReport}, preview ? "Hide report" : "Show last report")) : null,
    preview ? h(PanelSectionRow, null, h("img", {src:preview, alt:"Benchmark report", style:{width:"100%", height:"auto"}})) : null,
    !running && status?.last_csv ? h(PanelSectionRow, null, h(Field, {label:"Files saved in Downloads", childrenLayout:"below"}, h("div", {style:{fontSize:"0.8em",wordBreak:"break-all"}}, status.last_csv))) : null
  );
}
const index = definePlugin(() => ({
  name:"SDC Benchmark", titleView:h("div", {className:staticClasses.Title}, "SDC Benchmark"),
  content:h(Content), icon:h(FaChartLine), onDismount() {}
}));
export default index;
