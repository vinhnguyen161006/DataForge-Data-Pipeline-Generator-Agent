import type { Constraint } from "../../api/types";

const LIST_PARAMS = new Set(["values", "to_columns"]);

export function paramsToText(params: Constraint["params"]): string[] {
  return Object.entries(params).map(([name, value]) =>
    Array.isArray(value) ? `${name}=${value.join("|")}` : `${name}=${value}`,
  );
}

export function textToParams(lines: string[]): Constraint["params"] {
  return Object.fromEntries(
    lines
      .filter((line) => line.includes("="))
      .map((line) => {
        const [first, ...rest] = line.split("=");
        const name = first.trim();
        const value = rest.join("=");
        return [name, value !== "" && LIST_PARAMS.has(name) ? value.split("|") : value];
      }),
  );
}
