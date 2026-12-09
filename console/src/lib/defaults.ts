/**
 * The chaos panel's "default fault profile" / "healing toggle" (§9.14.3) have no server-side
 * endpoint to back them — `roc serve` has no "set the default for new runs" concept, only
 * per-run overrides on `POST /api/runs`. So these are a console-only convenience: persisted in
 * `localStorage`, read by `IncidentsPage`'s Start Run dialog to pre-fill its own fields. Per-run
 * choices in that dialog always win; this only changes what the dialog opens with.
 */
const KEY = "roc-console:run-defaults";

export interface RunDefaults {
  faultProfile: string;
  healing: boolean;
}

export const DEFAULT_RUN_DEFAULTS: RunDefaults = { faultProfile: "none", healing: true };

export function readRunDefaults(): RunDefaults {
  try {
    const raw = localStorage.getItem(KEY);
    if (!raw) return DEFAULT_RUN_DEFAULTS;
    return { ...DEFAULT_RUN_DEFAULTS, ...JSON.parse(raw) };
  } catch {
    return DEFAULT_RUN_DEFAULTS;
  }
}

export function writeRunDefaults(defaults: RunDefaults): void {
  try {
    localStorage.setItem(KEY, JSON.stringify(defaults));
  } catch {
    /* private mode / storage disabled — the dialog just keeps its built-in defaults */
  }
}
