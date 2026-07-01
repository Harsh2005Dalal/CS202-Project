"""
main.py - Complete pipeline: C -> CFG -> Analysis -> Optimizations -> Report
Supports:
  - Single file:    python main.py file.c
  - Whole folder:   python main.py path/to/dataset/ --batch
  - Limit files:    python main.py path/to/dataset/ --batch --limit 100
"""

import sys
import os
import csv
import copy
import time
import argparse
import pycparser
import networkx as nx
from pycparser import c_ast

from cfg_builder import CFGBuilder, BasicBlock
from analysis import ReachingDefinitions, LiveVariableAnalysis
from optimizations import (
    apply_constant_folding,
    apply_constant_propagation,
    apply_dead_code_elimination,
    apply_unreachable_code_removal,
    apply_cse,
    apply_licm,
    apply_taint_analysis,
)
from visualize import export_dot, render_dot, export_dot_string


# ── Parsing ───────────────────────────────────────────────────────────────────

FAKE_LIBC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_libc_include")

# SV-COMP uses these special macros — stub them out so pycparser doesn't crash
SVCOMP_DEFS = [
    "-D__VERIFIER_nondet_int()=0",
    "-D__VERIFIER_nondet_uint()=0",
    "-D__VERIFIER_nondet_char()=0",
    "-D__VERIFIER_nondet_long()=0",
    "-D__VERIFIER_nondet_ulong()=0",
    "-D__VERIFIER_nondet_bool()=0",
    "-D__VERIFIER_nondet_pointer()=0",
    "-D__VERIFIER_assume(x)=",
    "-D__VERIFIER_error()=",
    "-D__attribute__(x)=",
    "-D__extension__=",
    "-D__inline=",
    "-D__restrict=",
    "-D__volatile__=volatile",
    "-D__signed__=signed",
    "-D__builtin_expect(x,y)=x",
]


def parse_c_file(filepath):
    """
    Parse a C file into an AST.
    Tries cpp preprocessing first, then falls back to direct parse.
    Returns (ast, error_message).
    """
    # Strategy 1: With preprocessor (handles #include, #define, SV-COMP macros)
    try:
        ast = pycparser.parse_file(
            filepath,
            use_cpp=True,
            cpp_args=[f'-I{FAKE_LIBC}'] + SVCOMP_DEFS,
        )
        return ast, None
    except Exception:
        pass

    # Strategy 2: Strip preprocessor lines and parse directly
    try:
        with open(filepath, encoding='utf-8', errors='ignore') as f:
            code = f.read()
        clean_lines = [ln for ln in code.splitlines()
                       if not ln.strip().startswith('#')]
        clean_code = '\n'.join(clean_lines)
        ast = pycparser.CParser().parse(clean_code, filename=filepath)
        return ast, None
    except Exception as e2:
        return None, str(e2)


def get_func_params(func_def):
    """
    Extract parameter names from a function definition.
    Parameters are passed in by the caller — they are NOT uninitialized.
    We must exclude them from uninitialized-variable warnings.
    """
    params = set()
    try:
        if func_def.decl.type.args:
            for param in func_def.decl.type.args.params:
                if hasattr(param, 'name') and param.name:
                    params.add(param.name)
    except Exception:
        pass
    return params


def parse_c_string(source_code, filename='<string>'):
    """
    Parse C source from a string (no preprocessor). Strips # lines like parse fallback.
    Returns (ast, error_message).
    """
    try:
        clean_lines = [ln for ln in source_code.splitlines()
                       if not ln.strip().startswith('#')]
        clean_code = '\n'.join(clean_lines)
        ast = pycparser.CParser().parse(clean_code, filename=filename)
        return ast, None
    except Exception as e:
        return None, str(e)


def shallow_copy_cfg(graph):
    """
    Duplicate the CFG structure for before/after comparison. Uses copy.copy on each
    BasicBlock and shallow-copies the instruction list (same AST nodes as the live CFG).
    """
    if graph is None or graph.number_of_nodes() == 0:
        return nx.DiGraph()
    g = nx.DiGraph()
    for nid, data in graph.nodes(data=True):
        blk = data.get('block')
        if blk is None:
            continue
        nb = copy.copy(blk)
        nb.instructions = list(getattr(blk, 'instructions', []) or [])
        g.add_node(nid, block=nb)
    try:
        g.add_edges_from(graph.edges(data=True))
    except Exception:
        pass
    return g


def _timed_ms(fn):
    """Run fn() and return (result, elapsed_ms)."""
    t0 = time.perf_counter()
    result = fn()
    return result, (time.perf_counter() - t0) * 1000.0


def run_optimization_pipeline(graph, entry_id, exit_id):
    """
    Run all optimization passes in a fixed order. Returns:
      (list of change strings, taint issue dicts, timing dict in ms).
    """
    all_changes = []
    timings_ms = {}

    def run(name, fn):
        res, ms = _timed_ms(fn)
        timings_ms[name] = ms
        return res

    all_changes.extend(run('constant_folding', lambda: apply_constant_folding(graph)))
    all_changes.extend(run('constant_propagation',
                           lambda: apply_constant_propagation(graph, entry_id)))
    # Propagation exposes new constant sub-expressions (e.g. ``x = (1 + 2)``); fold again.
    all_changes.extend(run('constant_folding_after_prop',
                           lambda: apply_constant_folding(graph)))
    all_changes.extend(run('dead_code_elimination',
                           lambda: apply_dead_code_elimination(graph, exit_id)))
    all_changes.extend(run('unreachable_removal',
                           lambda: apply_unreachable_code_removal(graph, entry_id)))
    all_changes.extend(run('cse', lambda: apply_cse(graph)))
    all_changes.extend(run('licm', lambda: apply_licm(graph, entry_id)))
    taint_details, t_ms = _timed_ms(lambda: apply_taint_analysis(graph, entry_id))
    timings_ms['taint_analysis'] = t_ms

    return all_changes, taint_details, timings_ms


# ── Single function pipeline ──────────────────────────────────────────────────

def process_function(func_def, output_dir="output", func_name=None, make_png=True):
    """Run the full pipeline on a single C function."""
    BasicBlock._id_counter = 0
    name = func_name or (func_def.decl.name if func_def else "unknown")
    os.makedirs(output_dir, exist_ok=True)

    # Phase 1: Build CFG
    builder = CFGBuilder()
    graph, entry, exit_block = builder.build(func_def)

    nodes_before = graph.number_of_nodes()
    edges_before = graph.number_of_edges()

    dot_before = os.path.join(output_dir, f"{name}_before.dot")
    export_dot(graph, title=f"{name} (Before)", filename=dot_before)
    if make_png:
        render_dot(dot_before, fmt="png")

    # Phase 2: Static Analysis (on the pre-optimization CFG, matching prior behavior)
    params = get_func_params(func_def)

    rd = ReachingDefinitions(graph, entry.id, predefined_vars=params)
    uninit_issues = rd.find_uninitialized_uses(ignore_vars=params)

    lva = LiveVariableAnalysis(graph, exit_block.id)
    dead_issues = lva.find_dead_assignments()

    # Phase 3: Optimizations (constant folding … + bonus CSE / LICM, then taint scan)
    all_changes, taint_details, opt_timings_ms = run_optimization_pipeline(
        graph, entry.id, exit_block.id)

    nodes_after = graph.number_of_nodes()
    edges_after = graph.number_of_edges()

    dot_after = os.path.join(output_dir, f"{name}_after.dot")
    export_dot(graph, title=f"{name} (After)", filename=dot_after)
    if make_png:
        render_dot(dot_after, fmt="png")

    report_path = os.path.join(output_dir, f"{name}_report.txt")
    write_report(report_path, name, graph, rd, lva,
                 uninit_issues, dead_issues, all_changes, taint_details,
                 opt_timings_ms, nodes_before, edges_before, nodes_after, edges_after)

    return {
        'function': name,
        'blocks': nodes_after,
        'edges': edges_after,
        'nodes_before': nodes_before,
        'edges_before': edges_before,
        'nodes_after': nodes_after,
        'edges_after': edges_after,
        'uninit_issues': len(uninit_issues),
        'dead_issues': len(dead_issues),
        'optimizations': len(all_changes),
        'taint_issues': len(taint_details),
        'uninit_details': uninit_issues,
        'dead_details': dead_issues,
        'opt_details': all_changes,
        'taint_details': taint_details,
        'timings_ms': opt_timings_ms,
    }


def process_code(source_code, function_name=None):
    """
    End-to-end pipeline on in-memory C source for tooling / dashboards.

    Data flow: source string → pycparser AST → CFGBuilder (NetworkX DiGraph) →
    run_optimization_pipeline (mutates CFG in place) → export_dot_string (Graphviz).

    Returns a dict with optimized and original graphs, DOT strings, logs, taint
    results, and CFG size metrics. On parse failure, returns {'error': ...} with
    graph fields set to None without raising.
    """
    empty_stats = {
        'nodes_before': 0,
        'nodes_after': 0,
        'edges_before': 0,
        'edges_after': 0,
    }
    ast, err = parse_c_string(source_code)
    if ast is None:
        return {
            'error': err or 'parse failed',
            'graph': None,
            'original_graph': None,
            'dot': '',
            'dot_original': '',
            'changes': [],
            'taint_details': [],
            'stats': empty_stats,
            'timings_ms': {},
            'function': None,
            'available_functions': [],
        }

    functions = [node for _, node in ast.children()
                 if isinstance(node, c_ast.FuncDef)]
    names = []
    for f in functions:
        try:
            names.append(f.decl.name)
        except Exception:
            names.append('?')

    if not functions:
        return {
            'error': 'No functions found',
            'graph': None,
            'original_graph': None,
            'dot': '',
            'dot_original': '',
            'changes': [],
            'taint_details': [],
            'stats': empty_stats,
            'timings_ms': {},
            'function': None,
            'available_functions': [],
        }

    func_def = None
    if function_name:
        for f in functions:
            try:
                if f.decl.name == function_name:
                    func_def = f
                    break
            except Exception:
                continue
        if func_def is None:
            return {
                'error': f"Function '{function_name}' not found",
                'graph': None,
                'original_graph': None,
                'dot': '',
                'dot_original': '',
                'changes': [],
                'taint_details': [],
                'stats': empty_stats,
                'timings_ms': {},
                'function': function_name,
                'available_functions': names,
            }
    else:
        func_def = functions[0]

    fname = func_def.decl.name if func_def.decl else 'unknown'

    BasicBlock._id_counter = 0
    builder = CFGBuilder()
    graph, entry, exit_block = builder.build(func_def)

    original_graph = shallow_copy_cfg(graph)

    nb = graph.number_of_nodes()
    eb = graph.number_of_edges()

    changes, taint_details, timings_ms = run_optimization_pipeline(
        graph, entry.id, exit_block.id)

    na = graph.number_of_nodes()
    ea = graph.number_of_edges()

    dot_opt = export_dot_string(graph, title=f"{fname} (optimized)")
    dot_orig = export_dot_string(original_graph, title=f"{fname} (original)")

    return {
        'error': None,
        'graph': graph,
        'original_graph': original_graph,
        'dot': dot_opt,
        'dot_original': dot_orig,
        'changes': changes,
        'taint_details': taint_details,
        'stats': {
            'nodes_before': nb,
            'nodes_after': na,
            'edges_before': eb,
            'edges_after': ea,
        },
        'timings_ms': timings_ms,
        'function': fname,
        'available_functions': names,
    }


# ── Single file pipeline ──────────────────────────────────────────────────────

def process_file(filepath, output_dir="output", make_png=True, verbose=True):
    """Parse and process all functions in one C file."""
    if verbose:
        print(f"\nProcessing: {filepath}")

    ast, err = parse_c_file(filepath)
    if ast is None:
        if verbose:
            print(f"  [SKIP] Parse failed: {err[:100]}")
        return None, f"parse_error: {err[:80]}"

    functions = [node for _, node in ast.children()
                 if isinstance(node, c_ast.FuncDef)]
    if not functions:
        if verbose:
            print(f"  [SKIP] No functions found.")
        return None, "no_functions"

    if verbose:
        names = [f.decl.name for f in functions]
        print(f"  Found {len(functions)} function(s): {names}")

    results = []
    for func in functions:
        fname = func.decl.name
        try:
            r = process_function(func, output_dir=output_dir,
                                 func_name=fname, make_png=make_png)
            results.append(r)
            if verbose:
                print(f"  [{fname}] {r['blocks']} blocks | "
                      f"{r['uninit_issues']} uninit | "
                      f"{r['dead_issues']} dead | "
                      f"{r['optimizations']} opts | "
                      f"{r.get('taint_issues', 0)} taint")
                for issue in r['uninit_details']:
                    print(f"    [!] {issue['block']}: '{issue['variable']}' may be uninitialized")
                for issue in r['dead_details']:
                    print(f"    [D] {issue['block']}: dead assign '{issue['instruction']}'")
                for t in r.get('taint_details', []):
                    print(f"    [T] {t.get('block')}: '{t.get('variable')}' -> {t.get('sink')}")
                for c in r['opt_details']:
                    print(f"    [O] {c}")
        except Exception as e:
            if verbose:
                print(f"  [{fname}] ERROR: {e}")
            results.append({'function': fname, 'error': str(e)})

    return results, None


# ── Batch mode ────────────────────────────────────────────────────────────────

def collect_c_files(root_dir, extensions=('.c', '.i')):
    """Recursively collect all C files under root_dir."""
    found = []
    for dirpath, _, filenames in os.walk(root_dir):
        for fname in filenames:
            if fname.endswith(extensions):
                found.append(os.path.join(dirpath, fname))
    return sorted(found)


def process_batch(root_dir, output_dir="output", limit=None,
                  make_png=False, verbose=False):
    """Process an entire dataset folder and write a summary CSV."""
    files = collect_c_files(root_dir)
    if limit:
        files = files[:limit]

    print(f"\nBatch mode: {len(files)} C files found under '{root_dir}'")
    if limit:
        print(f"  (limited to first {limit})")
    print(f"  Output -> {output_dir}")
    print(f"  PNGs   -> {'yes' if make_png else 'no  (add --png to enable)'}")
    print()

    os.makedirs(output_dir, exist_ok=True)
    csv_path = os.path.join(output_dir, "batch_summary.csv")

    rows = []
    total_funcs = total_uninit = total_dead = total_opts = total_taint = skipped = 0

    for i, fpath in enumerate(files):
        rel = os.path.relpath(fpath, root_dir)
        safe = rel.replace(os.sep, '_').replace('/', '_')
        file_out = os.path.join(output_dir, safe.rstrip('.ci'))

        results, err = process_file(fpath, output_dir=file_out,
                                    make_png=make_png, verbose=verbose)
        if err:
            skipped += 1
            rows.append({'file': rel, 'function': '', 'status': err,
                         'blocks': '', 'edges': '', 'uninit_issues': '',
                         'dead_issues': '', 'optimizations': '',
                         'taint_issues': ''})
        else:
            for r in results:
                if 'error' in r:
                    rows.append({'file': rel, 'function': r['function'],
                                 'status': f"error:{r['error'][:50]}",
                                 'blocks': '', 'edges': '', 'uninit_issues': '',
                                 'dead_issues': '', 'optimizations': '',
                                 'taint_issues': ''})
                else:
                    total_funcs += 1
                    total_uninit += r['uninit_issues']
                    total_dead += r['dead_issues']
                    total_opts += r['optimizations']
                    total_taint += r.get('taint_issues', 0)
                    rows.append({
                        'file': rel, 'function': r['function'], 'status': 'ok',
                        'blocks': r['blocks'], 'edges': r['edges'],
                        'uninit_issues': r['uninit_issues'],
                        'dead_issues': r['dead_issues'],
                        'optimizations': r['optimizations'],
                        'taint_issues': r.get('taint_issues', 0),
                    })

        if (i + 1) % 50 == 0 or (i + 1) == len(files):
            print(f"  [{i+1}/{len(files)}] skipped={skipped} funcs={total_funcs}")

    # Write CSV summary
    fields = ['file', 'function', 'status', 'blocks', 'edges',
              'uninit_issues', 'dead_issues', 'optimizations', 'taint_issues']
    with open(csv_path, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)

    print(f"\n{'='*60}")
    print(f"BATCH COMPLETE")
    print(f"{'='*60}")
    print(f"  Files processed : {len(files) - skipped} / {len(files)}")
    print(f"  Files skipped   : {skipped}  (parse errors)")
    print(f"  Functions total : {total_funcs}")
    print(f"  Uninit issues   : {total_uninit}")
    print(f"  Dead assignments: {total_dead}")
    print(f"  Optimizations   : {total_opts}")
    print(f"  Taint warnings  : {total_taint}")
    print(f"  CSV saved at    : {csv_path}")


# ── Report writer ─────────────────────────────────────────────────────────────

def write_report(path, name, graph, rd, lva,
                 uninit_issues, dead_issues, all_changes, taint_details=None,
                 opt_timings_ms=None, nodes_before=None, edges_before=None,
                 nodes_after=None, edges_after=None):
    taint_details = taint_details or []
    opt_timings_ms = opt_timings_ms or {}
    with open(path, 'w', encoding='utf-8') as f:
        f.write(f"CFG Analysis Report: {name}\n")
        f.write("=" * 60 + "\n\n")

        if nodes_before is not None and nodes_after is not None:
            f.write("CFG METRICS (before / after optimization)\n")
            f.write("-" * 40 + "\n")
            f.write(f"  Nodes: {nodes_before} -> {nodes_after}\n")
            if edges_before is not None and edges_after is not None:
                f.write(f"  Edges: {edges_before} -> {edges_after}\n")
            f.write("\n")

        if opt_timings_ms:
            f.write("OPTIMIZATION TIMINGS (ms)\n")
            f.write("-" * 40 + "\n")
            for k in sorted(opt_timings_ms.keys()):
                f.write(f"  {k:24s}: {opt_timings_ms[k]:.3f}\n")
            f.write("\n")

        f.write("BASIC BLOCKS\n")
        f.write("-" * 40 + "\n")
        for nid, data in sorted(graph.nodes(data=True)):
            block = data['block']
            f.write(f"BB{nid} [{block.label or ''}]\n")
            f.write(f"  Instructions    : {block.display_name()}\n")
            f.write(f"  IN (ReachDefs)  : {rd.IN.get(nid, set())}\n")
            f.write(f"  IN (LiveVars)   : {lva.IN.get(nid, set())}\n")
            f.write(f"  OUT (LiveVars)  : {lva.OUT.get(nid, set())}\n\n")

        f.write("\nSTATIC ANALYSIS RESULTS\n")
        f.write("-" * 40 + "\n")
        if uninit_issues:
            f.write("Uninitialized Variable Issues:\n")
            for i in uninit_issues:
                f.write(f"  * {i['block']}: variable '{i['variable']}'\n")
        else:
            f.write("No uninitialized variable issues.\n")

        if dead_issues:
            f.write("\nDead Assignments:\n")
            for i in dead_issues:
                f.write(f"  * {i['block']}: '{i['instruction']}'\n")
        else:
            f.write("\nNo dead assignments.\n")

        f.write("\nOPTIMIZATIONS APPLIED\n")
        f.write("-" * 40 + "\n")
        if all_changes:
            for c in all_changes:
                f.write(f"  -> {c}\n")
        else:
            f.write("  No optimizations applied.\n")

        f.write("\nTAINT ANALYSIS\n")
        f.write("-" * 40 + "\n")
        if taint_details:
            for t in taint_details:
                f.write(
                    f"  [!] {t.get('block','?')}: variable '{t.get('variable','?')}' "
                    f"-> sink {t.get('sink','?')} - {t.get('issue','')}\n"
                )
        else:
            f.write("  No taint warnings (or no tainted flow to sinks).\n")


# ── CLI ───────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="C -> CFG -> Analysis -> Optimization pipeline",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python main.py examples/example1.c
  python main.py path/to/sv-benchmarks/c/ --batch --limit 50
  python main.py path/to/Project_CodeNet/data/ --batch --limit 100 --png

Interactive CFG + optimization dashboard (install streamlit; Graphviz on PATH for CLI PNGs):
  streamlit run app.py
  python app.py
        """
    )
    parser.add_argument("path", help="C file or dataset folder")
    parser.add_argument("--output", default="output", help="Output directory")
    parser.add_argument("--batch", action="store_true",
                        help="Process entire folder recursively")
    parser.add_argument("--limit", type=int, default=None,
                        help="Max files in batch mode")
    parser.add_argument("--png", action="store_true",
                        help="Generate PNG diagrams (slow on large datasets)")
    parser.add_argument("--verbose", action="store_true",
                        help="Print per-function details in batch mode")
    args = parser.parse_args()

    if args.batch or os.path.isdir(args.path):
        process_batch(root_dir=args.path, output_dir=args.output,
                      limit=args.limit, make_png=args.png, verbose=args.verbose)
    else:
        if not os.path.exists(args.path):
            print(f"Error: not found: {args.path}")
            sys.exit(1)
        results, err = process_file(args.path, output_dir=args.output,
                                    make_png=True, verbose=True)
        if results:
            print(f"\n{'='*60}\nSUMMARY\n{'='*60}")
            for r in results:
                if 'error' not in r:
                    print(f"  {r['function']:20s} | {r['blocks']} blocks | "
                          f"{r['uninit_issues']} uninit | "
                          f"{r['dead_issues']} dead | "
                          f"{r['optimizations']} opts | "
                          f"{r.get('taint_issues', 0)} taint")


if __name__ == "__main__":
    main()
