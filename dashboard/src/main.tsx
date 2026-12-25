import { render } from "preact";
import { useEffect, useMemo, useState } from "preact/hooks";
import { change, count, diff, type Filter, filterResults, money, percent, words } from "./logic";
import "./style.css";
import type { Comparison, PromptVersions, Result, Run, RunInfo } from "./types";

interface Embedded {
  runs: Run[];
  comparisons: Comparison[];
}
type View =
  { page: "runs" } | { page: "run"; id: string } | { page: "compare"; a: string; b: string } | { page: "prompts" };

const holder = document.getElementById("data");
const embedded: Embedded | null = holder ? JSON.parse(holder.textContent ?? "null") : null;

async function api<T>(path: string): Promise<T> {
  const response = await fetch(path);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error ?? `HTTP ${response.status}`);
  return data;
}

function useData<T>(load: () => Promise<T>, key: string): { data?: T; error?: string } {
  const [state, setState] = useState<{ data?: T; error?: string }>({});
  useEffect(() => {
    let current = true;
    setState({});
    load().then(
      (data) => current && setState({ data }),
      (error: Error) => current && setState({ error: error.message }),
    );
    return () => {
      current = false;
    };
  }, [key]);
  return state;
}

function parseView(hash: string): View {
  const [page, a, b] = hash.replace(/^#\/?/, "").split("/").map(decodeURIComponent);
  if (page === "run" && a) return { page, id: a };
  if (page === "compare" && a && b) return { page, a, b };
  if (page === "prompts") return { page };
  return { page: "runs" };
}

const label = (run: RunInfo) => `${run.prompt.name}@${run.prompt.version}`;

function Loading({ error }: { error?: string }) {
  return (
    <p class="note" role={error ? "alert" : "status"}>
      {error ?? "Loading…"}
    </p>
  );
}

function PassBar({ run }: { run: RunInfo }) {
  const s = run.summary;
  const title = `${percent(s.pass_rate)}, 95% interval ${percent(s.pass_low)} to ${percent(s.pass_high)}`;
  return (
    <svg class="bar" viewBox="0 0 100 10" preserveAspectRatio="none" role="img" aria-label={title}>
      <title>{title}</title>
      <rect class="track" width="100" height="10" />
      <rect class="value" width={s.pass_rate * 100} height="10" />
      <rect class="interval" x={s.pass_low * 100} y="4" width={(s.pass_high - s.pass_low) * 100} height="2" />
    </svg>
  );
}

function Runs() {
  const { data, error } = useData(
    () => (embedded ? Promise.resolve<RunInfo[]>(embedded.runs) : api<RunInfo[]>("/api/runs")),
    "runs",
  );
  const [chosen, setChosen] = useState<string[]>([]);
  if (!data) return <Loading error={error} />;
  if (!data.length) return <p class="note">No runs yet. Start one with: promptbench run SUITE</p>;
  const toggle = (id: string) =>
    setChosen((old) => (old.includes(id) ? old.filter((x) => x !== id) : [...old.slice(-1), id]));
  // The older run is A, whatever order the boxes were ticked in.
  const [a, b] = data
    .map((r) => r.id)
    .filter((id) => chosen.includes(id))
    .sort();
  return (
    <section>
      <div class="head">
        <h1>Runs</h1>
        {!embedded && (
          <button type="button" disabled={!b} onClick={() => (location.hash = `/compare/${a}/${b}`)}>
            {b ? "Compare" : "Select two runs to compare"}
          </button>
        )}
      </div>
      <div class="scroll">
        <table>
          <thead>
            <tr>
              {!embedded && <th aria-label="Select" />}
              <th>Prompt</th>
              <th>Suite</th>
              <th>Model</th>
              <th colSpan={2}>Passed</th>
              <th class="num">Median latency</th>
              <th class="num">Tokens in / out</th>
              <th class="num">Cost</th>
              <th>Started (UTC)</th>
            </tr>
          </thead>
          <tbody>
            {data.map((run) => (
              <tr key={run.id}>
                {!embedded && (
                  <td>
                    <input
                      type="checkbox"
                      aria-label={`Select ${label(run)} ${run.id}`}
                      checked={chosen.includes(run.id)}
                      onChange={() => toggle(run.id)}
                    />
                  </td>
                )}
                <td>
                  <a href={`#/run/${run.id}`}>{label(run)}</a>
                </td>
                <td>{run.suite}</td>
                <td>{run.model.name}</td>
                <td class="num">
                  {run.summary.passed}/{run.summary.cases}
                </td>
                <td>
                  <PassBar run={run} />
                </td>
                <td class="num">{count(run.summary.latency_p50, " ms")}</td>
                <td class="num">
                  {count(run.summary.input_tokens)} / {count(run.summary.output_tokens)}
                </td>
                <td class="num">{money(run.summary.cost)}</td>
                <td>{run.created.slice(0, 16).replace("T", " ")}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

const loadRun = (id: string): Promise<Run> => {
  if (!embedded) return api<Run>(`/api/run?id=${encodeURIComponent(id)}`);
  const run = embedded.runs.find((r) => r.id === id);
  return run ? Promise.resolve(run) : Promise.reject(new Error("This run is not in the report"));
};

function Facts({ items }: { items: [string, string][] }) {
  return (
    <dl class="facts">
      {items.map(([name, value]) => (
        <div key={name}>
          <dt>{name}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

function PromptText({ run }: { run: Run }) {
  return (
    <details>
      <summary>Prompt text</summary>
      {run.prompt.system && <pre>{run.prompt.system}</pre>}
      <pre>{run.prompt.user}</pre>
    </details>
  );
}

function ResultRow({ result, run }: { result: Result; run: Run }) {
  const inputs = run.cases.find((c) => c.id === result.case)?.vars ?? {};
  return (
    <details class={`result ${result.passed ? "pass" : "fail"}`}>
      <summary>
        <span class="state">{result.passed ? "✓ passed" : "✕ failed"}</span>
        <b>{result.case}</b>
        <span class="preview">{result.error || result.output}</span>
        <span class="num">{count(result.latency_ms, " ms")}</span>
      </summary>
      {Object.entries(inputs).map(([name, value]) => (
        <div key={name}>
          <h3>{name}</h3>
          <pre>{value}</pre>
        </div>
      ))}
      <h3>{result.error ? "Error" : "Answer"}</h3>
      <pre>{result.error || result.output}</pre>
      <ul class="checks">
        {result.checks.map((check, i) => (
          <li key={i}>
            {check.passed ? "✓" : "✕"} {check.type}
            {check.detail && `: ${check.detail}`}
          </li>
        ))}
      </ul>
    </details>
  );
}

function RunPage({ id }: { id: string }) {
  const { data: run, error } = useData(() => loadRun(id), id);
  const [filter, setFilter] = useState<Filter>({ show: "all", search: "" });
  const rows = useMemo(() => (run ? filterResults(run.results, filter) : []), [run, filter]);
  if (!run) return <Loading error={error} />;
  const s = run.summary;
  return (
    <section>
      <h1>{label(run)}</h1>
      <p class="note">
        {run.suite}, {run.model.name} ({run.model.provider}, {run.model.model}), {run.id}
      </p>
      <Facts
        items={[
          ["Passed", `${s.passed} of ${s.cases}`],
          ["95% interval", `${percent(s.pass_low)} to ${percent(s.pass_high)}`],
          ["Median latency", count(s.latency_p50, " ms")],
          ["95th percentile", count(s.latency_p95, " ms")],
          ["Tokens in / out", `${count(s.input_tokens)} / ${count(s.output_tokens)}`],
          ["Cost", money(s.cost)],
        ]}
      />
      <PromptText run={run} />
      <div class="filters">
        {(["all", "failed", "passed"] as const).map((show) => (
          <button
            type="button"
            key={show}
            aria-pressed={filter.show === show}
            onClick={() => setFilter({ ...filter, show })}
          >
            {show}
          </button>
        ))}
        <input
          type="search"
          placeholder="Search cases and answers"
          aria-label="Search cases and answers"
          value={filter.search}
          onInput={(event) => setFilter({ ...filter, search: event.currentTarget.value })}
        />
        <span class="note">{rows.length} answers</span>
      </div>
      {rows.slice(0, 500).map((r) => (
        <ResultRow key={`${r.case}/${r.repeat}`} result={r} run={run} />
      ))}
      {rows.length > 500 && <p class="note">Showing the first 500. Narrow the search to see others.</p>}
    </section>
  );
}

function Diff({ a, b, lines = false }: { a: string; b: string; lines?: boolean }) {
  const parts = useMemo(() => {
    const split = lines ? (text: string) => text.split(/(?<=\n)/) : words;
    return diff(split(a), split(b));
  }, [a, b, lines]);
  return (
    <pre class="diff">
      {parts.map((part, i) => {
        const Tag = part.kind === "added" ? "ins" : part.kind === "removed" ? "del" : "span";
        return <Tag key={i}>{part.text}</Tag>;
      })}
    </pre>
  );
}

function CaseGroup({ title, ids, a, b }: { title: string; ids: string[]; a: Run; b: Run }) {
  const first = (run: Run, id: string) =>
    run.results.find((r) => r.case === id && !r.passed) ?? run.results.find((r) => r.case === id);
  return (
    <>
      <h2>
        {title} ({ids.length})
      </h2>
      {ids.map((id) => {
        const [x, y] = [first(a, id), first(b, id)];
        return (
          <details class="result" key={id}>
            <summary>
              <b>{id}</b>
              <span class="preview">
                {x?.output} → {y?.output}
              </span>
            </summary>
            <h3>Answer, A to B</h3>
            <Diff a={x?.output ?? ""} b={y?.output ?? ""} />
            <ul class="checks">
              {[...(x?.checks ?? []), ...(y?.checks ?? [])]
                .filter((c) => !c.passed)
                .map((c) => (
                  <li key={c.type + c.detail}>
                    ✕ {c.type}: {c.detail}
                  </li>
                ))}
            </ul>
          </details>
        );
      })}
    </>
  );
}

function ComparePage({ a, b }: { a: string; b: string }) {
  const { data, error } = useData(async () => {
    if (!embedded) {
      return api<{ runs: [Run, Run]; comparison: Comparison }>(
        `/api/compare?a=${encodeURIComponent(a)}&b=${encodeURIComponent(b)}`,
      );
    }
    const comparison = embedded.comparisons.find((c) => c.a.id === a && c.b.id === b);
    if (!comparison) throw new Error("This comparison is not in the report");
    return { runs: [await loadRun(a), await loadRun(b)] as [Run, Run], comparison };
  }, `${a}/${b}`);
  if (!data) return <Loading error={error} />;
  const { comparison: c, runs } = data;
  const [x, y] = runs;
  return (
    <section>
      <h1>
        <span class="tag a">A</span> {c.a.prompt} <span class="tag b">B</span> {c.b.prompt}
      </h1>
      {!c.same_model && <p class="note">The two runs used different models or settings.</p>}
      <div class="pair">
        {[x, y].map((run, i) => (
          <div key={run.id}>
            <span class={`tag ${i ? "b" : "a"}`}>{i ? "B" : "A"}</span>
            <a href={`#/run/${run.id}`}>
              {i ? c.passed_b : c.passed_a} of {c.cases} passed
            </a>
            <PassBar run={run} />
          </div>
        ))}
      </div>
      <Facts
        items={[
          ["Broken in B", String(c.broken.length)],
          ["Fixed in B", String(c.fixed.length)],
          ["p-value", c.p_value < 0.001 ? "< 0.001" : c.p_value.toFixed(3)],
          ["Median latency", change(c.latency_change)],
          ["Output tokens", change(c.output_token_change)],
          ["Cost", change(c.cost_change)],
        ]}
      />
      <h2>Prompt changes</h2>
      {x.prompt.system !== y.prompt.system && <Diff a={x.prompt.system} b={y.prompt.system} lines />}
      <Diff a={x.prompt.user} b={y.prompt.user} lines />
      <CaseGroup title="Broken in B" ids={c.broken} a={x} b={y} />
      <CaseGroup title="Fixed in B" ids={c.fixed} a={x} b={y} />
    </section>
  );
}

function PromptsPage() {
  const { data, error } = useData(() => api<PromptVersions[]>("/api/prompts"), "prompts");
  if (!data) return <Loading error={error} />;
  return (
    <section>
      <h1>Prompts</h1>
      {data.map((prompt) => (
        <article key={prompt.name}>
          <h2>{prompt.name}</h2>
          {prompt.versions
            .map((version, i) => {
              const before = prompt.versions[i - 1];
              const text = (p: typeof version) => (p.system ? `${p.system}\n---\n${p.user}` : p.user);
              return (
                <details key={version.version} open={i === prompt.versions.length - 1}>
                  <summary>
                    {version.version}
                    {before && <span class="note"> compared with {before.version}</span>}
                  </summary>
                  <Diff a={before ? text(before) : text(version)} b={text(version)} lines />
                </details>
              );
            })
            .reverse()}
        </article>
      ))}
    </section>
  );
}

function App() {
  const [view, setView] = useState(() => parseView(location.hash));
  useEffect(() => {
    const update = () => {
      setView(parseView(location.hash));
      scrollTo(0, 0);
    };
    addEventListener("hashchange", update);
    return () => removeEventListener("hashchange", update);
  }, []);
  return (
    <>
      <header>
        <a class="brand" href="#/">
          <span aria-hidden="true">&gt;_</span> PromptBench
        </a>
        <nav>
          <a href="#/" aria-current={view.page === "runs" ? "page" : undefined}>
            Runs
          </a>
          {embedded?.comparisons.map((c) => (
            <a key={c.a.id + c.b.id} href={`#/compare/${c.a.id}/${c.b.id}`}>
              {c.a.prompt} vs {c.b.prompt}
            </a>
          ))}
          {!embedded && (
            <a href="#/prompts" aria-current={view.page === "prompts" ? "page" : undefined}>
              Prompts
            </a>
          )}
        </nav>
      </header>
      <main>
        {view.page === "runs" && <Runs />}
        {view.page === "run" && <RunPage id={view.id} />}
        {view.page === "compare" && <ComparePage a={view.a} b={view.b} />}
        {view.page === "prompts" && <PromptsPage />}
      </main>
    </>
  );
}

const root = document.getElementById("app");
if (root) render(<App />, root);
