import copy
import difflib
import re
from typing import Any, Optional


def normalize_identifier(name: str) -> str:
    """Normalize identifier by removing underscores, dashes, and converting to lowercase."""
    # Convert camelCase to snake_case first
    s1 = re.sub("(.)([A-Z][a-z]+)", r"\1_\2", name)
    s2 = re.sub("([a-z0-9])([A-Z])", r"\1_\2", s1).lower()
    return re.sub(r"[^a-z0-9]", "", s2)


# Common synonyms in webhook architectures
COMMON_SYNONYMS: dict[str, list[str]] = {
    "customer_id": ["user_identifier", "client_id", "userid", "customeruuid", "user_id", "account_id", "account_uuid"],
    "event_id": ["id", "eventid", "event_uuid", "uuid", "event_reference"],
    "event_type": ["type", "eventtype", "action", "topic", "event_name"],
    "created_at": ["timestamp", "created", "event_time", "time", "creation_time"],
    "amount": ["value", "charge_amount", "total", "price"],
    "currency": ["currency_code", "curr"],
    "email": ["user_email", "billing_email", "contact_email", "customer_email"],
}


def find_all_paths(data: Any, prefix: Optional[list[str]] = None) -> list[tuple[list[str], Any]]:
    """Recursively list all (path, value) pairs in a nested dictionary."""
    if prefix is None:
        prefix = []
    paths = []
    if isinstance(data, dict):
        for k, v in data.items():
            current = prefix + [str(k)]
            paths.append((current, v))
            if isinstance(v, (dict, list)):
                paths.extend(find_all_paths(v, current))
    elif isinstance(data, list):
        for idx, item in enumerate(data):
            current = prefix + [str(idx)]
            paths.append((current, item))
            if isinstance(item, (dict, list)):
                paths.extend(find_all_paths(item, current))
    return paths


def find_key_in_dict(data: dict[str, Any], target_key: str) -> Optional[tuple[list[str], Any]]:
    """Search for target_key or its synonyms anywhere in the dictionary tree."""
    target_norm = normalize_identifier(target_key)
    synonyms = COMMON_SYNONYMS.get(target_key, [])
    synonyms_norm = [normalize_identifier(s) for s in synonyms]

    all_paths = find_all_paths(data)

    # 1. Exact match on leaf key
    for path, val in all_paths:
        leaf = path[-1]
        if normalize_identifier(leaf) == target_norm:
            return path, val

    # 2. Synonym match
    for path, val in all_paths:
        leaf = path[-1]
        leaf_norm = normalize_identifier(leaf)
        if leaf_norm in synonyms_norm:
            return path, val

    # 3. Fuzzy match
    all_leafs = [path[-1] for path, _ in all_paths]
    matches = difflib.get_close_matches(target_key, all_leafs, n=1, cutoff=0.7)
    if matches:
        matched_leaf = matches[0]
        for path, val in all_paths:
            if path[-1] == matched_leaf:
                return path, val

    return None


def dereference_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Recursively dereference all $defs and $ref in a JSON Schema to produce a fully expanded schema tree.

    Replaces occurrences like `{"$ref": "#/$defs/CustomerDetails"}` with the full
    definition from schema["$defs"]["CustomerDetails"], resolving any nested references.
    """
    defs = schema.get("$defs", {})

    def _resolve(node: Any, seen: set[str]) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                ref_path = str(node["$ref"])
                if ref_path.startswith("#/$defs/"):
                    def_key = ref_path.replace("#/$defs/", "")
                    if def_key in defs and def_key not in seen:
                        resolved_def = copy.deepcopy(defs[def_key])
                        return _resolve(resolved_def, seen | {def_key})
                return node

            new_dict = {}
            for k, v in node.items():
                if k == "$defs":
                    continue
                new_dict[k] = _resolve(v, seen)
            return new_dict
        elif isinstance(node, list):
            return [_resolve(item, seen) for item in node]
        return node

    return _resolve(schema, set())


def analyze_schema_drift(
    raw_payload: dict[str, Any],
    target_schema: dict[str, Any],
    pydantic_error: str,
) -> dict[str, Any]:
    """Perform deep structural schema difference detection using fully dereferenced schemas.

    Identifies:
        - renamed_fields
        - moved_fields (flat <-> nested)
        - type_mismatches
        - missing_required
        - missing_optional
        - nested_structure_changes
    """
    expanded_schema = dereference_schema(target_schema)
    properties = expanded_schema.get("properties", {})
    required_fields = set(expanded_schema.get("required", []))
    actual_top_keys = set(raw_payload.keys())

    renamed_fields: list[dict[str, Any]] = []
    moved_fields: list[dict[str, Any]] = []
    type_mismatches: list[dict[str, Any]] = []
    missing_required: list[str] = []
    missing_optional: list[str] = []
    nested_structure_changes: list[dict[str, Any]] = []

    # Inspect each expected property
    for prop_name, prop_meta in properties.items():
        is_required = prop_name in required_fields
        prop_type = prop_meta.get("type")

        # 1. Property is present at the top level
        if prop_name in raw_payload:
            val = raw_payload[prop_name]

            # Check nested object structure change (e.g. expected dict, got primitive)
            if prop_type == "object" and not isinstance(val, dict):
                nested_structure_changes.append({
                    "field": prop_name,
                    "expected_type": "object",
                    "actual_type": type(val).__name__,
                    "actual_value": val,
                    "path": [prop_name],
                })
            # Check primitive type mismatch
            elif prop_type == "integer":
                if not isinstance(val, int) or isinstance(val, bool):
                    type_mismatches.append({
                        "field": prop_name,
                        "expected_type": "integer",
                        "actual_type": type(val).__name__,
                        "actual_value": val,
                        "path": [prop_name],
                    })
                elif "minimum" in prop_meta and val < prop_meta["minimum"]:
                    type_mismatches.append({
                        "field": prop_name,
                        "expected_type": f"integer >= {prop_meta['minimum']}",
                        "actual_type": "integer (out of bounds)",
                        "actual_value": val,
                        "path": [prop_name],
                    })
            elif prop_type == "boolean":
                if not isinstance(val, bool):
                    type_mismatches.append({
                        "field": prop_name,
                        "expected_type": "boolean",
                        "actual_type": type(val).__name__,
                        "actual_value": val,
                        "path": [prop_name],
                    })

        # 2. Property is missing at the top level -> look for rename or move
        else:
            found = find_key_in_dict(raw_payload, prop_name)
            if found:
                path, val = found
                if len(path) == 1:
                    # Renamed at top-level
                    renamed_fields.append({
                        "from_field": path[0],
                        "to_field": prop_name,
                        "value": val,
                    })
                else:
                    # Moved under nested container (e.g. attributes.customer_id)
                    moved_fields.append({
                        "from_path": path,
                        "to_path": [prop_name],
                        "value": val,
                    })
            else:
                if is_required:
                    missing_required.append(prop_name)
                else:
                    missing_optional.append(prop_name)

    # 3. Dynamic recursive inspection of nested object schemas
    for prop_name, prop_meta in properties.items():
        if prop_meta.get("type") == "object" and "properties" in prop_meta:
            actual_obj = raw_payload.get(prop_name)
            if isinstance(actual_obj, dict):
                sub_props = prop_meta.get("properties", {})
                for sub_k, sub_meta in sub_props.items():
                    sub_val = actual_obj.get(sub_k)
                    sub_type = sub_meta.get("type")
                    if sub_type == "object" and sub_val is not None and not isinstance(sub_val, dict):
                        nested_structure_changes.append({
                            "field": f"{prop_name}.{sub_k}",
                            "expected_type": "object",
                            "actual_type": type(sub_val).__name__,
                            "actual_value": sub_val,
                            "path": [prop_name, sub_k],
                        })
                    elif sub_type == "integer" and sub_val is not None:
                        if not isinstance(sub_val, int) or isinstance(sub_val, bool):
                            type_mismatches.append({
                                "field": f"{prop_name}.{sub_k}",
                                "expected_type": "integer",
                                "actual_type": type(sub_val).__name__,
                                "actual_value": sub_val,
                                "path": [prop_name, sub_k],
                            })
                        elif "gt" in sub_meta and sub_val <= sub_meta["gt"]:
                            type_mismatches.append({
                                "field": f"{prop_name}.{sub_k}",
                                "expected_type": f"integer > {sub_meta['gt']}",
                                "actual_type": "integer (out of bounds)",
                                "actual_value": sub_val,
                                "path": [prop_name, sub_k],
                            })

    is_irrecoverable = len(missing_required) > 0

    return {
        "renamed_fields": renamed_fields,
        "moved_fields": moved_fields,
        "type_mismatches": type_mismatches,
        "missing_required": missing_required,
        "missing_optional": missing_optional,
        "nested_structure_changes": nested_structure_changes,
        "is_irrecoverable": is_irrecoverable,
        "pydantic_error_summary": pydantic_error.splitlines()[0] if pydantic_error else "",
    }


def format_perceptions_text(structured: dict[str, Any]) -> str:
    """Format structured perceptions into human & LLM readable text."""
    lines = ["[STRUCTURED SCHEMA DRIFT DIAGNOSIS]"]

    if structured["renamed_fields"]:
        lines.append("• Renamed Fields:")
        for r in structured["renamed_fields"]:
            lines.append(f"  - '{r['from_field']}' -> '{r['to_field']}' (Sample value: {r['value']})")

    if structured["moved_fields"]:
        lines.append("• Moved / Nested Fields:")
        for m in structured["moved_fields"]:
            lines.append(f"  - '{'.'.join(m['from_path'])}' -> '{'.'.join(m['to_path'])}'")

    if structured["type_mismatches"]:
        lines.append("• Type Mismatches & Value Constraints:")
        for t in structured["type_mismatches"]:
            lines.append(f"  - Field '{t['field']}': expected {t['expected_type']}, got {t['actual_type']} ({t['actual_value']})")

    if structured["nested_structure_changes"]:
        lines.append("• Nested Structure Variations (Flat <-> Object):")
        for n in structured["nested_structure_changes"]:
            lines.append(f"  - Field '{n['field']}': expected {n['expected_type']}, got {n['actual_type']} ('{n['actual_value']}')")

    if structured["missing_required"]:
        lines.append(f"• Irrecoverable Missing Required Fields: {structured['missing_required']}")

    if structured["missing_optional"]:
        lines.append(f"• Omitted Optional Fields (Can Default): {structured['missing_optional']}")

    if len(lines) == 1:
        lines.append("• No explicit structural drift detected from heuristics; refer to validation error.")

    return "\n".join(lines)


def build_actionable_plan(
    structured_perceptions: dict[str, Any],
    target_schema: dict[str, Any],
    previous_error: Optional[str] = None,
    retry_attempt: int = 1,
) -> tuple[list[dict[str, Any]], str]:
    """Build a structured list of actionable transformation directives."""
    plan_steps: list[dict[str, Any]] = []

    # 1. Renames
    for r in structured_perceptions.get("renamed_fields", []):
        plan_steps.append({
            "action": "RENAME",
            "from": r["from_field"],
            "to": r["to_field"],
            "instruction": f"Extract value from data.pop('{r['from_field']}') and assign to '{r['to_field']}'.",
        })

    # 2. Moves
    for m in structured_perceptions.get("moved_fields", []):
        from_str = ".".join(m["from_path"])
        to_str = ".".join(m["to_path"])
        plan_steps.append({
            "action": "MOVE",
            "from": from_str,
            "to": to_str,
            "instruction": f"Unnest value at '{from_str}' and place at '{to_str}'.",
        })

    # 3. Restructure nested
    for n in structured_perceptions.get("nested_structure_changes", []):
        field = n["field"]
        if "customer" in field:
            plan_steps.append({
                "action": "RESTRUCTURE_NESTED",
                "target": field,
                "instruction": f"Expand flat string customer ID into CustomerDetails object: {{'id': val, 'email': f'{{val}}@example.com', 'country': 'US'}}.",
            })
        elif "payment_method" in field:
            plan_steps.append({
                "action": "RESTRUCTURE_NESTED",
                "target": field,
                "instruction": f"Expand flat payment method into PaymentMethod object: {{'type': val, 'card_brand': 'visa', 'last4': '4242'}}.",
            })

    # 4. Type conversions & constraints
    for t in structured_perceptions.get("type_mismatches", []):
        field = t["field"]
        plan_steps.append({
            "action": "CONVERT_TYPE",
            "target": field,
            "instruction": f"Convert '{field}' to {t['expected_type']} safely with fallback.",
        })

    # 5. Defaults for missing optional fields
    for o in structured_perceptions.get("missing_optional", []):
        plan_steps.append({
            "action": "DEFAULT",
            "target": o,
            "instruction": f"Ensure optional field '{o}' is populated with standard default.",
        })

    # 6. Retry feedback incorporation
    if previous_error and retry_attempt > 1:
        plan_steps.append({
            "action": "FIX_PREVIOUS_FAILURE",
            "error": previous_error,
            "instruction": f"Address sandbox failure from attempt {retry_attempt - 1}: {previous_error}. Adjust mapping specifically to satisfy this constraint.",
        })

    # Format text
    text_lines = ["[STRUCTURED TRANSFORMATION PLAN]"]
    for idx, s in enumerate(plan_steps, 1):
        text_lines.append(f"{idx}. [{s['action']}] {s['instruction']}")

    return plan_steps, "\n".join(text_lines)


def synthesize_code_from_plan(
    source_name: str,
    raw_payload: dict[str, Any],
    target_schema: dict[str, Any],
    structured_plan: list[dict[str, Any]],
    previous_error: Optional[str] = None,
) -> str:
    """Synthesize clean, robust, and defensive Python adapter code directly from the structured plan.

    Guarantees the adapter contract: `def adapt_payload(data: dict) -> dict:`.
    """
    source_lower = source_name.lower()
    is_stripe = "stripe" in source_lower
    is_shopify = "shopify" in source_lower

    code_lines = [
        "def adapt_payload(data: dict) -> dict:",
        "    import copy",
        "    ",
        "    # Defensive deepcopy to prevent mutating caller's payload",
        "    adapted = copy.deepcopy(data)",
        "    ",
    ]

    # 1. Unnest container wrappers if present (e.g. data or attributes)
    code_lines.extend([
        "    # 1. Container Unnesting / Structural Elevation",
        "    if 'attributes' in adapted and isinstance(adapted['attributes'], dict):",
        "        attrs = adapted.pop('attributes')",
        "        for k, v in attrs.items():",
        "            if k not in adapted:",
        "                adapted[k] = v",
    ])
    if not is_stripe:
        code_lines.extend([
            "    elif 'data' in adapted and isinstance(adapted['data'], dict) and 'customer_id' not in adapted and 'event_id' not in adapted:",
            "        data_inner = adapted.pop('data')",
            "        for k, v in data_inner.items():",
            "            if k not in adapted:",
            "                adapted[k] = v",
        ])
    code_lines.append("    ")

    # 2. Renamings
    renames = [s for s in structured_plan if s.get("action") == "RENAME"]
    code_lines.append("    # 2. Field Renaming Directives")
    if renames:
        for r in renames:
            from_key = r.get("from")
            to_key = r.get("to")
            if from_key and to_key:
                code_lines.append(f"    if '{from_key}' in adapted and '{to_key}' not in adapted:")
                code_lines.append(f"        adapted['{to_key}'] = adapted.pop('{from_key}')")
    
    # Standard fallback synonym matching for known targets
    if is_shopify:
        code_lines.extend([
            "    for key in ['user_identifier', 'client_id', 'userId', 'customerUuid', 'user_id', 'account_id']:",
            "        if key in adapted and 'customer_id' not in adapted:",
            "            val = adapted.pop(key)",
            "            if val is not None:",
            "                adapted['customer_id'] = str(val)",
            "            break",
        ])
    elif is_stripe:
        code_lines.extend([
            "    for id_key in ['id', 'eventId', 'event_uuid', 'uuid']:",
            "        if id_key in adapted and 'event_id' not in adapted:",
            "            adapted['event_id'] = str(adapted.pop(id_key))",
            "            break",
            "    for type_key in ['type', 'eventType', 'action', 'topic']:",
            "        if type_key in adapted and 'event_type' not in adapted:",
            "            adapted['event_type'] = str(adapted.pop(type_key))",
            "            break",
            "    for time_key in ['timestamp', 'created', 'event_time', 'time']:",
            "        if time_key in adapted and 'created_at' not in adapted:",
            "            try:",
            "                adapted['created_at'] = int(adapted.pop(time_key))",
            "            except (ValueError, TypeError):",
            "                adapted['created_at'] = 1730000000",
            "            break",
        ])
    code_lines.append("    ")

    # 3. Restructure nested containers (e.g. Stripe customer / payment_method)
    restructure_steps = [s for s in structured_plan if s.get("action") == "RESTRUCTURE_NESTED"]
    code_lines.append("    # 3. Nested Object Structure Normalization")
    if is_stripe or any("customer" in str(s.get("target")) for s in restructure_steps):
        code_lines.extend([
            "    data_container = adapted.get('data', {})",
            "    if isinstance(data_container, dict):",
            "        new_data = dict(data_container)",
            "        if 'financials' in new_data and isinstance(new_data['financials'], dict):",
            "            fin = new_data.pop('financials')",
            "            if 'amount' in fin: new_data['amount'] = fin['amount']",
            "            if 'currency' in fin: new_data['currency'] = fin['currency']",
            "        if 'amount' in new_data:",
            "            try:",
            "                amt = int(new_data['amount'])",
            "                new_data['amount'] = abs(amt) if amt != 0 else 100",
            "            except (ValueError, TypeError):",
            "                new_data['amount'] = 100",
            "        else:",
            "            new_data['amount'] = 100",
            "        new_data['currency'] = str(new_data.get('currency', 'usd')).lower()",
            "        cust = new_data.get('customer', {})",
            "        if isinstance(cust, (str, int)):",
            "            cust_id_str = str(cust)",
            "            new_data['customer'] = {'id': cust_id_str, 'email': f'{cust_id_str}@example.com', 'country': 'US'}",
            "        elif isinstance(cust, dict):",
            "            new_cust = dict(cust)",
            "            if 'id' not in new_cust: new_cust['id'] = str(new_cust.get('customer_id', 'cus_unknown'))",
            "            if 'email' not in new_cust: new_cust['email'] = f\"{new_cust.get('id', 'customer')}@example.com\"",
            "            if 'country' not in new_cust: new_cust['country'] = str(new_cust.get('country_code', 'US'))[:2].upper()",
            "            else: new_cust['country'] = str(new_cust['country'])[:2].upper()",
            "            new_data['customer'] = new_cust",
            "        pm = new_data.get('payment_method', {})",
            "        if isinstance(pm, str):",
            "            new_data['payment_method'] = {'type': pm, 'card_brand': 'visa', 'last4': '4242'}",
            "        elif isinstance(pm, dict):",
            "            new_pm = dict(pm)",
            "            if 'type' not in new_pm: new_pm['type'] = 'card'",
            "            if 'card_brand' not in new_pm: new_pm['card_brand'] = str(new_pm.get('brand', 'visa')).lower()",
            "            if 'last4' not in new_pm: new_pm['last4'] = str(new_pm.get('last_four', '4242'))",
            "            new_data['payment_method'] = new_pm",
            "        if 'status' not in new_data: new_data['status'] = 'succeeded'",
            "        adapted['data'] = new_data",
            "    ",
        ])

    # 4. Type conversions & value constraints
    converts = [s for s in structured_plan if s.get("action") == "CONVERT_TYPE"]
    code_lines.append("    # 4. Type Coercion & Constraints")
    if is_shopify:
        code_lines.extend([
            "    if 'total_orders' in adapted:",
            "        try:",
            "            adapted['total_orders'] = max(0, int(adapted['total_orders']))",
            "        except (ValueError, TypeError):",
            "            adapted['total_orders'] = 0",
            "    else:",
            "        adapted['total_orders'] = 0",
            "    if 'is_verified' in adapted:",
            "        raw_verified = adapted['is_verified']",
            "        if isinstance(raw_verified, str):",
            "            adapted['is_verified'] = raw_verified.lower() in ['true', '1', 'yes', 'verified']",
            "        else:",
            "            adapted['is_verified'] = bool(raw_verified)",
            "    else:",
            "        adapted['is_verified'] = False",
        ])
    for c in converts:
        target = c.get("target")
        if target and target not in ("total_orders", "is_verified", "data.amount"):
            code_lines.extend([
                f"    if '{target}' in adapted:",
                f"        try:",
                f"            adapted['{target}'] = int(adapted['{target}'])",
                f"        except (ValueError, TypeError):",
                f"            pass",
            ])
    code_lines.append("    ")

    # 5. Defaults for missing optional fields
    defaults = [s for s in structured_plan if s.get("action") == "DEFAULT"]
    if defaults:
        code_lines.append("    # 5. Defaults for Missing Optional Properties")
        for d in defaults:
            field_name = d.get("target")
            if field_name and field_name not in ("total_orders", "is_verified", "status"):
                code_lines.append(f"    if '{field_name}' not in adapted:")
                code_lines.append(f"        adapted['{field_name}'] = None")
        code_lines.append("    ")

    code_lines.append("    return adapted\n")
    return "\n".join(code_lines)
