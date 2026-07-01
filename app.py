"""
app.py — Streamlit dashboard for the C → CFG optimization lab.

How data flows through the compiler pipeline
--------------------------------------------
1. The user edits C source in the left ``st.text_area``. When they click **Run
   pipeline**, this UI calls ``main.process_code(source)``.

2. ``process_code`` (see ``main.py``) parses the source with ``pycparser``,
   selects a ``c_ast.FuncDef``, and hands it to ``cfg_builder.CFGBuilder.build``,
   which constructs a ``networkx.DiGraph`` whose nodes are basic blocks
   (``BasicBlock`` objects with ``instructions`` lists of AST nodes).

3. ``main.run_optimization_pipeline`` applies the same passes as the CLI
   (constant folding through LICM) and then runs ``apply_taint_analysis`` on the
   **mutated** graph.

4. ``visualize.export_dot_string`` turns the chosen graph (original snapshot vs
   optimized) into a Graphviz DOT string. ``st.graphviz_chart`` renders that DOT
   in the browser without writing intermediate files.

This file only wires Streamlit widgets to ``main.process_code`` — all compiler
logic stays in ``main.py`` / ``optimizations.py`` for a single source of truth.

Run locally::

    streamlit run app.py
    python app.py
"""

import streamlit as st

from main import process_code

DEFAULT_SNIPPET = """int main(void) {
    int a = 1;
    int b = 2;
    int x;
    x = a + b;
    int y;
    y = a + b;
    return x + y;
}
"""


def main():
    st.set_page_config(
        page_title="CFG Optimizer Lab",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    st.title("CFG optimization pipeline")
    st.caption(
        "Parse C → build CFG → run optimizations (folding, propagation, DCE, "
        "unreachable removal, CSE, LICM) → taint scan → Graphviz view."
    )

    with st.sidebar:
        st.header("Options")
        target_fn = st.text_input(
            "Function to analyze (leave blank for the first function in the file)",
            value="",
            help="Useful when pasting a multi-function translation unit.",
        )
        show_stage = st.radio(
            "CFG visualization stage",
            ("Optimized CFG", "Original CFG (pre-optimization)"),
            index=0,
        )
        run_btn = st.button("Run pipeline", type="primary")

    left, right = st.columns(2, gap="large")
    with left:
        st.subheader("C source")
        source = st.text_area(
            "Paste C code here",
            value=DEFAULT_SNIPPET,
            height=420,
            label_visibility="collapsed",
        )

    with right:
        st.subheader("Control-flow graph")
        graph_placeholder = st.empty()

    if run_btn:
        with st.spinner("Running compiler pipeline…"):
            fn = target_fn.strip() or None
            result = process_code(source, function_name=fn)

        if result.get("error"):
            st.error(f"**Could not run pipeline:** {result['error']}")
            if result.get("available_functions"):
                st.info(
                    "Functions found in the last parse attempt: "
                    + ", ".join(result["available_functions"])
                )
        else:
            st.session_state["last_result"] = result

    result = st.session_state.get("last_result")
    if result and not result.get("error"):
        dot = (
            result["dot_original"]
            if show_stage.startswith("Original")
            else result["dot"]
        )
        with graph_placeholder:
            try:
                st.graphviz_chart(dot)
            except Exception as ex:
                st.warning(
                    "Graphviz rendering failed in Streamlit. "
                    "Ensure Graphviz is installed and on PATH. "
                    f"Details: {ex}"
                )
                with st.expander("DOT (text fallback)"):
                    st.code(dot, language="")

        st.subheader("Optimization logs / taint warnings / metrics")
        m1, m2, m3, m4 = st.columns(4)
        stats = result.get("stats") or {}
        m1.metric("Nodes (before → after)", f"{stats.get('nodes_before', 0)} → {stats.get('nodes_after', 0)}")
        m2.metric("Edges (before → after)", f"{stats.get('edges_before', 0)} → {stats.get('edges_after', 0)}")
        m3.metric("Optimization steps", len(result.get("changes") or []))
        m4.metric("Taint warnings", len(result.get("taint_details") or []))

        with st.expander("Applied optimizations (change log)", expanded=False):
            for line in result.get("changes") or []:
                st.text(line)
            if not result.get("changes"):
                st.caption("No transformations were recorded.")

        with st.expander("Taint analysis warnings", expanded=False):
            for t in result.get("taint_details") or []:
                st.warning(
                    f"{t.get('block', '?')}: variable **{t.get('variable', '?')}** "
                    f"reaches sink **{t.get('sink', '?')}** — {t.get('issue', '')}"
                )
            if not result.get("taint_details"):
                st.caption("No tainted values reached a dangerous sink.")

        with st.expander("Phase timings (ms)", expanded=False):
            tm = result.get("timings_ms") or {}
            if tm:
                for k in sorted(tm.keys()):
                    st.text(f"{k:24s} {tm[k]:.3f} ms")
            else:
                st.caption("No timing data.")

        st.caption(
            f"Active function: **{result.get('function')}** — "
            f"also defined here: {', '.join(result.get('available_functions') or [])}"
        )
    elif not run_btn:
        with graph_placeholder:
            st.info("Click **Run pipeline** in the sidebar to build and optimize the CFG.")


def _running_inside_streamlit():
    """
    True when Streamlit is executing this script (including reruns).
    Do NOT use ``'streamlit' in sys.argv`` — Streamlit often sets argv to only
    ``['.../app.py']``, which caused ``python app.py`` to recurse: each child
    thought it was not under Streamlit and spawned another ``streamlit run``.
    """
    try:
        from streamlit.runtime.scriptrunner import get_script_run_ctx
        return get_script_run_ctx() is not None
    except Exception:
        return False


if __name__ == "__main__":
    import os
    import subprocess
    import sys

    if _running_inside_streamlit():
        main()
        raise SystemExit(0)

    # ``python app.py`` bootstraps Streamlit once; the child inherits this flag
    # so we never nest another ``streamlit run`` if the script context is missing.
    if os.environ.get("_CS202_APP_STREAMLIT") == "1":
        main()
        raise SystemExit(0)

    env = os.environ.copy()
    env["_CS202_APP_STREAMLIT"] = "1"
    raise SystemExit(
        subprocess.call(
            [sys.executable, "-m", "streamlit", "run", __file__] + sys.argv[1:],
            env=env,
        )
    )
