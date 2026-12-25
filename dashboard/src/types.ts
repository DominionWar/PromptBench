export interface Check {
  type: string;
  passed: boolean;
  detail: string;
}
export interface Result {
  case: string;
  repeat: number;
  output: string;
  error: string;
  passed: boolean;
  checks: Check[];
  latency_ms: number | null;
  input_tokens: number | null;
  output_tokens: number | null;
  cost: number | null;
}
export interface Prompt {
  name: string;
  version: string;
  system: string;
  user: string;
}
export interface Summary {
  cases: number;
  passed: number;
  pass_rate: number;
  pass_low: number;
  pass_high: number;
  errors: number;
  latency_p50: number | null;
  latency_p95: number | null;
  input_tokens: number | null;
  output_tokens: number | null;
  cost: number | null;
}
export interface RunInfo {
  id: string;
  created: string;
  suite: string;
  prompt: Prompt;
  model: { name: string; provider: string; model: string };
  repeat: number;
  summary: Summary;
}
export interface Run extends RunInfo {
  cases: { id: string; vars: Record<string, string> }[];
  results: Result[];
}
export interface Comparison {
  a: { id: string; prompt: string; model: string };
  b: { id: string; prompt: string; model: string };
  cases: number;
  not_compared: number;
  same_model: boolean;
  passed_a: number;
  passed_b: number;
  broken: string[];
  fixed: string[];
  p_value: number;
  latency_change: number | null;
  cost_change: number | null;
  output_token_change: number | null;
}
export interface PromptVersions {
  name: string;
  versions: Prompt[];
}
