// Tiny validator for the actual draft-2020-12 subset in ELI, not general JSON Schema.
const schema = require("../../schema/eli.schema.json");
const { createHash } = require("node:crypto");

function valid(value, rule = schema) {
  if (typeof rule === "boolean") return rule;
  if (rule.$ref)
    return valid(
      value,
      rule.$ref
        .split("/")
        .slice(1)
        .reduce((o, k) => o[k], schema),
    );
  if (rule.oneOf && rule.oneOf.filter((r) => valid(value, r)).length !== 1)
    return false;
  if (rule.anyOf && !rule.anyOf.some((r) => valid(value, r))) return false;
  if (rule.allOf && !rule.allOf.every((r) => valid(value, r))) return false;
  if (
    rule.prefixItems &&
    Array.isArray(value) &&
    !rule.prefixItems.every((r, i) => i >= value.length || valid(value[i], r))
  )
    return false;
  if (rule.enum && !rule.enum.includes(value)) return false;
  if ("const" in rule && value !== rule.const) return false;
  switch (rule.type) {
    case undefined:
      return true;
    case "null":
      return value === null;
    case "boolean":
      return typeof value === "boolean";
    case "object":
      return (
        value !== null &&
        typeof value === "object" &&
        !Array.isArray(value) &&
        (rule.required || []).every((k) => Object.hasOwn(value, k)) &&
        Object.entries(rule.dependentRequired || {}).every(
          ([k, keys]) =>
            !Object.hasOwn(value, k) ||
            keys.every((name) => Object.hasOwn(value, name)),
        ) &&
        Object.entries(rule.properties || {}).every(
          ([k, r]) => !Object.hasOwn(value, k) || valid(value[k], r),
        )
      );
    case "array":
      return (
        Array.isArray(value) &&
        !(value.length < rule.minItems || value.length > rule.maxItems) &&
        (!rule.contains ||
          value.filter((v) => valid(v, rule.contains)).length >=
            (rule.minContains ?? 1)) &&
        value.every((v, i) =>
          valid(v, rule.prefixItems?.[i] ?? rule.items ?? true),
        )
      );
    case "string":
      return (
        typeof value === "string" &&
        !(
          [...value].length > rule.maxLength ||
          [...value].length < rule.minLength
        ) &&
        (!rule.pattern || new RegExp(rule.pattern, "u").test(value))
      );
    case "integer":
    case "number":
      return (
        Number.isFinite(value) &&
        (rule.type !== "integer" || Number.isInteger(value)) &&
        !(
          value < rule.minimum ||
          value > rule.maximum ||
          value <= rule.exclusiveMinimum ||
          value >= rule.exclusiveMaximum
        )
      );
    default:
      throw Error("Unhandled schema type: " + rule.type);
  }
}

// A snapshot carries inline samples and patterns. Validate the referenced
// collections too, not just a manifest whose SHA paths look reasonable.
function snapshot({ lanes, cuts, samples, ...manifest }) {
  const sha = (data) => createHash("sha256").update(data).digest("hex");
  return (
    valid(lanes, schema.$defs.lanes) &&
    valid(cuts, schema.$defs.cuts) &&
    valid({
      ...manifest,
      lanes: "patterns/" + sha(JSON.stringify(lanes)) + ".json",
      cuts: "chop_maps/" + sha(JSON.stringify(cuts)) + ".json",
      samples: samples.map(
        (s) => "samples/" + sha(Buffer.from(s, "base64")) + ".wav",
      ),
    })
  );
}

module.exports = { valid, snapshot };
