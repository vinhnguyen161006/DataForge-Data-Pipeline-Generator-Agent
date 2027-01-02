import assert from "node:assert/strict";
import { test } from "node:test";
import { paramsToText, textToParams } from "../src/components/gate/constraintParams.ts";

test("editing constraint parameters keeps the types the backend requires", () => {
  const params = {
    values: ["Pass"],
    to_model: "dim_course",
    to_columns: ["code_module", "code_presentation"],
    expression: "first_name || last_name <> ''",
  };
  assert.deepEqual(textToParams(paramsToText(params)), params);
});

test("lines without a value are not turned into a list", () => {
  assert.deepEqual(textToParams(["values=", "not a parameter"]), { values: "" });
});
