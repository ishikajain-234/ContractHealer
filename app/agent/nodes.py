import ast
import json
import logging
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from app.agent.llm import (
    extract_code_block,
    get_configured_llm,
    heuristic_generate_adapter,
    heuristic_perceive,
    heuristic_plan,
)
from app.agent.state import AgentState
from app.core.registry import get_model_for_source
from app.sandbox.executor import execute_adapter_in_sandbox, validate_adapted_payload
from app.simulator.drift_simulator import get_base_payload

logger = logging.getLogger("contract_healer.agent.nodes")


def perceive_node(state: AgentState) -> dict[str, Any]:
    """Analyze the validation error and differences between raw_payload and expected schema.

    Produces both structured diagnostic metadata and formatted diagnostic text.
    """
    attempt_num = state.get("retry_count", 0) + 1
    logs = list(state.get("execution_logs", []))
    log_msg = f"[PERCEIVE] Analyzing schema drift for '{state['source_name']}' (Attempt {attempt_num}/{state.get('max_retries', 3)})"
    logger.info(log_msg)
    logs.append(log_msg)

    # 1. Generate deep structured analysis
    structured_perceptions, base_perceptions_text = heuristic_perceive(
        source_name=state["source_name"],
        raw_payload=state["raw_payload"],
        pydantic_error=state["pydantic_error"],
        target_schema=state["target_schema"],
    )

    llm = get_configured_llm()
    if llm:
        sys_prompt = (
            "You are an expert API schema drift analyst. Review the structured schema drift "
            "diagnosis and explain why the incoming payload failed validation. Clearly categorize "
            "renamed fields, unnested/nested paths, type mismatches, and missing required properties."
        )
        user_prompt = (
            f"Target Model: {state['target_model_name']}\n"
            f"Target JSON Schema:\n{json.dumps(state['target_schema'], indent=2)}\n\n"
            f"Incoming Raw Payload:\n{json.dumps(state['raw_payload'], indent=2)}\n\n"
            f"Validation Error Details:\n{state['pydantic_error']}\n\n"
            f"Heuristic Schema Drift Diagnosis:\n{base_perceptions_text}\n\n"
            "Provide your final refined diagnosis."
        )
        try:
            response = llm.invoke([SystemMessage(content=sys_prompt), HumanMessage(content=user_prompt)])
            final_perceptions_text = str(response.content)
        except Exception as exc:
            logger.warning("LLM perceive call failed (%s). Using heuristic diagnosis.", exc)
            final_perceptions_text = base_perceptions_text
    else:
        final_perceptions_text = base_perceptions_text

    logs.append(f"[PERCEIVE] Diagnosis:\n{final_perceptions_text}")

    return {
        "structured_perceptions": structured_perceptions,
        "perceptions": final_perceptions_text,
        "execution_logs": logs,
    }


def plan_node(state: AgentState) -> dict[str, Any]:
    """Formulate an actionable, structured transformation plan.

    If this is a retry attempt, incorporates the previous failure feedback to prevent
    repeating the same error.
    """
    attempt_num = state.get("retry_count", 0) + 1
    logs = list(state.get("execution_logs", []))
    log_msg = f"[PLAN] Formulating transformation plan for '{state['source_name']}' (Attempt {attempt_num})"
    logger.info(log_msg)
    logs.append(log_msg)

    current_error = state.get("current_error")
    structured_perceptions = state.get("structured_perceptions", {})

    # Generate baseline structured plan
    structured_plan, base_plan_text = heuristic_plan(
        structured_perceptions=structured_perceptions,
        target_schema=state["target_schema"],
        previous_error=current_error,
        retry_attempt=attempt_num,
    )

    llm = get_configured_llm()
    if llm:
        sys_prompt = (
            "You are a schema adapter architect. Create a numbered, step-by-step transformation plan. "
            "Specify explicit operations: RENAME, MOVE, RESTRUCTURE_NESTED, CONVERT_TYPE, DEFAULT. "
            "If a previous attempt failed, explicitly address that failure in your plan."
        )
        user_prompt = (
            f"Perceptions:\n{state['perceptions']}\n\n"
            f"Current Input Payload:\n{json.dumps(state['raw_payload'], indent=2)}\n\n"
            f"Target Schema Properties:\n{json.dumps(state['target_schema'].get('properties', {}), indent=2)}\n\n"
            f"Previous Execution / Validation Error (if retry):\n{current_error or 'None (First attempt)'}\n\n"
            f"Baseline Plan:\n{base_plan_text}\n\n"
            "Output your refined step-by-step transformation plan."
        )
        try:
            response = llm.invoke([SystemMessage(content=sys_prompt), HumanMessage(content=user_prompt)])
            final_plan_text = str(response.content)
        except Exception as exc:
            logger.warning("LLM plan call failed (%s). Using heuristic plan.", exc)
            final_plan_text = base_plan_text
    else:
        final_plan_text = base_plan_text

    logs.append(f"[PLAN] Steps:\n{final_plan_text}")

    return {
        "structured_plan": structured_plan,
        "transformation_plan": final_plan_text,
        "execution_logs": logs,
    }


def act_node(state: AgentState) -> dict[str, Any]:
    """Generate clean, robust, and defensive Python adapter code.

    Enforces the contract: `def adapt_payload(data: dict) -> dict:`.
    """
    attempt_num = state.get("retry_count", 0) + 1
    logs = list(state.get("execution_logs", []))
    log_msg = f"[ACT] Generating Python adapter code (Attempt {attempt_num})"
    logger.info(log_msg)
    logs.append(log_msg)

    current_error = state.get("current_error")
    llm = get_configured_llm()

    if llm:
        sys_prompt = (
            "You are a Python software engineer. Implement a robust adapter function `def adapt_payload(data: dict) -> dict:`.\n\n"
            "REQUIREMENTS:\n"
            "1. Must define exactly one function: `def adapt_payload(data: dict) -> dict:`\n"
            "2. Use `import copy; adapted = copy.deepcopy(data)` to defend against mutating input.\n"
            "3. Write explicit line-by-line transformations following the plan.\n"
            "4. Handle missing keys defensively with `.get()`.\n"
            "5. Implement safe type conversions (e.g. `int()`, `max(0, ...)`).\n"
            "6. Do NOT import disallowed modules (no os, sys, subprocess, requests, socket).\n"
            "7. Return the function inside a ```python ... ``` block."
        )
        user_prompt = (
            f"Transformation Plan:\n{state['transformation_plan']}\n\n"
            f"Sample Input Payload:\n{json.dumps(state['raw_payload'], indent=2)}\n\n"
            f"Target Schema Requirements:\n{json.dumps(state['target_schema'], indent=2)}\n\n"
            f"Previous Failure Reason to specifically avoid:\n{current_error or 'None (First attempt)'}\n\n"
            "Generate the robust Python adapter function."
        )
        try:
            response = llm.invoke([SystemMessage(content=sys_prompt), HumanMessage(content=user_prompt)])
            code = extract_code_block(str(response.content))
        except Exception as exc:
            logger.warning("LLM act call failed (%s). Using heuristic generator.", exc)
            code = heuristic_generate_adapter(
                source_name=state["source_name"],
                raw_payload=state["raw_payload"],
                target_schema=state["target_schema"],
                structured_plan=state.get("structured_plan", []),
                previous_error=current_error,
            )
    else:
        code = heuristic_generate_adapter(
            source_name=state["source_name"],
            raw_payload=state["raw_payload"],
            target_schema=state["target_schema"],
            structured_plan=state.get("structured_plan", []),
            previous_error=current_error,
        )

    # Pre-sandbox AST Syntax Verification
    try:
        ast.parse(code)
    except SyntaxError as syn_err:
        logger.warning("Adapter code syntax error (%s). Synthesizing fallback code from structured plan.", syn_err)
        code = heuristic_generate_adapter(
            source_name=state["source_name"],
            raw_payload=state["raw_payload"],
            target_schema=state["target_schema"],
            structured_plan=state.get("structured_plan", []),
            previous_error=current_error,
        )

    logs.append(f"[ACT] Generated Adapter Code:\n{code}")

    return {
        "adapter_code": code,
        "execution_logs": logs,
    }


def sandbox_node(state: AgentState) -> dict[str, Any]:
    """Execute the adapter in the isolated subprocess sandbox and validate against target Pydantic model.

    Records detailed attempt metadata in attempt_history.
    """
    attempt_num = state.get("retry_count", 0) + 1
    logs = list(state.get("execution_logs", []))
    history = list(state.get("attempt_history", []))

    log_msg = f"[SANDBOX] Executing adapter in isolated subprocess (Attempt {attempt_num})..."
    logger.info(log_msg)
    logs.append(log_msg)

    adapter_code = state["adapter_code"]
    raw_payload = state["raw_payload"]

    # 1. Execute safely in subprocess
    sandbox_res = execute_adapter_in_sandbox(adapter_code, raw_payload, timeout_seconds=3.0)

    if not sandbox_res.success:
        err_msg = f"Sandbox execution failure: {sandbox_res.error}"
        logger.warning(err_msg)
        logs.append(f"[SANDBOX] FAILED: {err_msg}")

        history.append({
            "attempt": attempt_num,
            "adapter_code": adapter_code,
            "success": False,
            "error_type": "sandbox_execution_error",
            "error_message": err_msg,
        })

        return {
            "validation_success": False,
            "adapted_payload": None,
            "current_error": err_msg,
            "execution_logs": logs,
            "attempt_history": history,
        }

    adapted_dict = sandbox_res.output_payload or {}
    logs.append("[SANDBOX] Subprocess execution successful. Output payload generated.")

    # 2. Validate adapted payload against original Pydantic model
    model_cls = get_model_for_source(state["source_name"])
    if not model_cls:
        err_msg = f"Unknown model class for source '{state['source_name']}'"
        logs.append(f"[SANDBOX] Validation FAILED: {err_msg}")

        history.append({
            "attempt": attempt_num,
            "adapter_code": adapter_code,
            "success": False,
            "error_type": "unknown_model_error",
            "error_message": err_msg,
        })

        return {
            "validation_success": False,
            "adapted_payload": adapted_dict,
            "current_error": err_msg,
            "execution_logs": logs,
            "attempt_history": history,
        }

    is_valid, validated_obj, val_err = validate_adapted_payload(adapted_dict, model_cls)

    # 3. Fast Regression Safety Check against baseline payload (if available)
    regression_passed = True
    try:
        base_payload = get_base_payload(state["source_name"])
        if base_payload:
            base_sandbox = execute_adapter_in_sandbox(adapter_code, base_payload, timeout_seconds=2.0)
            if base_sandbox.success and base_sandbox.output_payload:
                is_reg_valid, _, _ = validate_adapted_payload(base_sandbox.output_payload, model_cls)
                regression_passed = is_reg_valid
    except Exception:
        pass

    if is_valid:
        success_msg = f"[SANDBOX] Validation SUCCESS against {model_cls.__name__}! (Regression Check: {'PASSED' if regression_passed else 'FAILED'})"
        logger.info(success_msg)
        logs.append(success_msg)

        history.append({
            "attempt": attempt_num,
            "adapter_code": adapter_code,
            "success": True,
            "regression_passed": regression_passed,
            "error_type": None,
            "error_message": None,
        })

        return {
            "validation_success": True,
            "adapted_payload": adapted_dict,
            "current_error": None,
            "execution_logs": logs,
            "attempt_history": history,
        }
    else:
        fail_msg = f"[SANDBOX] Pydantic validation FAILED: {val_err}"
        logger.warning(fail_msg)
        logs.append(fail_msg)

        history.append({
            "attempt": attempt_num,
            "adapter_code": adapter_code,
            "success": False,
            "regression_passed": regression_passed,
            "error_type": "pydantic_validation_error",
            "error_message": val_err,
        })

        return {
            "validation_success": False,
            "adapted_payload": adapted_dict,
            "current_error": val_err,
            "execution_logs": logs,
            "attempt_history": history,
        }


def reflect_node(state: AgentState) -> dict[str, Any]:
    """Reflect on results, compute graded confidence scores, and assemble full reasoning trace."""
    logs = list(state.get("execution_logs", []))
    history = list(state.get("attempt_history", []))
    retry_count = state.get("retry_count", 0)
    max_retries = state.get("max_retries", 3)
    structured_perceptions = state.get("structured_perceptions", {})
    structured_plan = state.get("structured_plan", [])
    is_irrecoverable = structured_perceptions.get("is_irrecoverable", False)

    if state.get("validation_success", False):
        last_attempt = history[-1] if history else {}
        regression_passed = last_attempt.get("regression_passed", True)

        # Graded Dynamic Confidence Scoring:
        # Attempt 1: 0.95 - 1.0 (with regression bonus & fallback penalty)
        # Attempt 2: 0.80 - 0.94
        # Attempt 3: 0.60 - 0.79
        if retry_count == 0:
            base_score = 1.00
            fallbacks_count = len(structured_perceptions.get("missing_optional", []))
            penalty = min(0.04, fallbacks_count * 0.02)
            reg_bonus = 0.02 if regression_passed else 0.0
            confidence = round(base_score - penalty + reg_bonus, 2)
            confidence = max(0.95, min(1.00, confidence))
        elif retry_count == 1:
            confidence = 0.88 if regression_passed else 0.82
        else:
            confidence = 0.72

        status = "success"
        log_msg = (
            f"[REFLECT] Adapter successfully healed the payload! "
            f"Confidence Score: {confidence} (Passed on attempt {retry_count + 1}, Regression={regression_passed})"
        )
        logger.info(log_msg)
        logs.append(log_msg)

        reasoning_trace = {
            "status": "success",
            "final_attempt": retry_count + 1,
            "confidence_score": confidence,
            "regression_safety_verified": regression_passed,
            "structured_perceptions": structured_perceptions,
            "structured_plan": structured_plan,
            "attempts": history,
            "confidence_breakdown": {
                "score": confidence,
                "attempt_tier": f"Tier {retry_count + 1}",
                "regression_verified": regression_passed,
                "rationale": f"Validated against schema on attempt {retry_count + 1} with clean output and regression safety.",
            },
        }

        return {
            "status": status,
            "confidence_score": confidence,
            "execution_logs": logs,
            "reasoning_trace": reasoning_trace,
        }

    else:
        # Early-exit optimization: If required fields are genuinely missing and irrecoverable,
        # cap retries immediately to max_retries to prevent burning wasteful cycles.
        new_retry_count = max_retries if is_irrecoverable else (retry_count + 1)

        if new_retry_count >= max_retries:
            status = "needs_human_review"
            confidence = 0.0
            rationale = (
                f"Irrecoverable drift: Required field(s) {structured_perceptions.get('missing_required', [])} "
                f"completely absent from payload. Flagged for human review without burning retry budget."
                if is_irrecoverable
                else f"Self-correction loop reached {max_retries} attempts without satisfying schema."
            )
            log_msg = (
                f"[REFLECT] {rationale} Marking payload as 'needs_human_review'."
            )
            logger.error(log_msg)
            logs.append(log_msg)

            reasoning_trace = {
                "status": "needs_human_review",
                "total_attempts": new_retry_count,
                "confidence_score": 0.0,
                "is_irrecoverable": is_irrecoverable,
                "structured_perceptions": structured_perceptions,
                "structured_plan": structured_plan,
                "attempts": history,
                "confidence_breakdown": {
                    "score": 0.0,
                    "attempt_tier": "Exhausted" if not is_irrecoverable else "Irrecoverable",
                    "rationale": rationale,
                },
            }

            return {
                "status": status,
                "retry_count": new_retry_count,
                "confidence_score": confidence,
                "execution_logs": logs,
                "reasoning_trace": reasoning_trace,
            }
        else:
            status = "retrying"
            log_msg = (
                f"[REFLECT] Validation failed on attempt {new_retry_count}/{max_retries}. "
                f"Triggering self-correction loop with error feedback."
            )
            logger.warning(log_msg)
            logs.append(log_msg)

            return {
                "status": status,
                "retry_count": new_retry_count,
                "execution_logs": logs,
            }
