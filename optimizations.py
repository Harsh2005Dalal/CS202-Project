"""
Phase 3: Optimizations
Implements:
  1. Constant Folding      - Fold compile-time arithmetic (3 + 5 → 8)
  2. Constant Propagation  - Replace variable uses with known constant values
  3. Dead Code Elimination - Remove dead assignments (using LVA results)
  4. Unreachable Code Removal - Remove CFG nodes with no path from ENTRY
"""

from pycparser import c_ast
import copy
import networkx as nx
from cfg_builder import expr_to_str, node_to_str, BasicBlock
from analysis import (
    ReachingDefinitions,
    LiveVariableAnalysis,
    get_defs,
    _collect_uses,
)


# ──────────────────────────────────────────────
#  Optimization 1: Constant Folding
# ──────────────────────────────────────────────

FOLD_OPS = {
    '+':  lambda a, b: a + b,
    '-':  lambda a, b: a - b,
    '*':  lambda a, b: a * b,
    '/':  lambda a, b: a // b if b != 0 else None,
    '%':  lambda a, b: a % b if b != 0 else None,
    '<':  lambda a, b: int(a < b),
    '>':  lambda a, b: int(a > b),
    '<=': lambda a, b: int(a <= b),
    '>=': lambda a, b: int(a >= b),
    '==': lambda a, b: int(a == b),
    '!=': lambda a, b: int(a != b),
    '&&': lambda a, b: int(bool(a) and bool(b)),
    '||': lambda a, b: int(bool(a) or bool(b)),
}


def fold_expr(node):
    """
    Recursively fold constant expressions in an AST node.
    Returns a new node with constants computed at compile time.
    """
    if node is None:
        return None
    if isinstance(node, c_ast.BinaryOp):
        left = fold_expr(node.left)
        right = fold_expr(node.right)
        if isinstance(left, c_ast.Constant) and isinstance(right, c_ast.Constant):
            try:
                lval = int(left.value)
                rval = int(right.value)
                op_fn = FOLD_OPS.get(node.op)
                if op_fn is not None:
                    result = op_fn(lval, rval)
                    if result is not None:
                        return c_ast.Constant('int', str(result))
            except (ValueError, ZeroDivisionError):
                pass
        new_node = copy.copy(node)
        new_node.left = left
        new_node.right = right
        return new_node
    # Recursively handle other node types
    return node


def apply_constant_folding(graph):
    """Apply constant folding to all instructions in all basic blocks."""
    changes = []
    for nid, data in graph.nodes(data=True):
        block = data['block']
        for i, instr in enumerate(block.instructions):
            original = node_to_str(instr)
            if isinstance(instr, c_ast.Assignment):
                new_rvalue = fold_expr(instr.rvalue)
                if expr_to_str(new_rvalue) != expr_to_str(instr.rvalue):
                    instr.rvalue = new_rvalue
                    changes.append(f"BB{nid}: Folded '{original}' -> '{node_to_str(instr)}'")
            elif isinstance(instr, c_ast.Decl) and instr.init is not None:
                new_init = fold_expr(instr.init)
                if expr_to_str(new_init) != expr_to_str(instr.init):
                    instr.init = new_init
                    changes.append(f"BB{nid}: Folded '{original}' -> '{node_to_str(instr)}'")
    return changes


# ──────────────────────────────────────────────
#  Optimization 2: Constant Propagation
# ──────────────────────────────────────────────

def apply_constant_propagation(graph, entry_id):
    """
    Use Reaching Definitions to propagate known constant values forward.
    If x = 10 and x is not redefined, replace uses of x with 10.
    """
    changes = []
    blocks = {nid: data['block'] for nid, data in graph.nodes(data=True)}

    # Build a map: (var, block_id) -> constant value (if known)
    const_map = {}
    for bid, block in blocks.items():
        for instr in block.instructions:
            if isinstance(instr, c_ast.Decl) and isinstance(instr.init, c_ast.Constant):
                const_map[(instr.name, bid)] = instr.init.value
            elif isinstance(instr, c_ast.Assignment) and isinstance(instr.rvalue, c_ast.Constant):
                const_map[(expr_to_str(instr.lvalue), bid)] = instr.rvalue.value

    # Run reaching definitions
    rd = ReachingDefinitions(graph, entry_id)

    for bid, block in blocks.items():
        in_defs = rd.IN[bid]
        # Build const env: variable -> constant if ALL reaching defs agree on same const
        env = {}
        # Group by variable
        var_defs = {}
        for (var, def_bid) in in_defs:
            var_defs.setdefault(var, []).append(def_bid)
        for var, def_bids in var_defs.items():
            vals = [const_map.get((var, db)) for db in def_bids]
            if all(v is not None for v in vals) and len(set(vals)) == 1:
                env[var] = vals[0]

        # Replace variable uses in this block
        for instr in block.instructions:
            if isinstance(instr, c_ast.Assignment):
                new_rvalue = propagate_in_expr(instr.rvalue, env)
                if expr_to_str(new_rvalue) != expr_to_str(instr.rvalue):
                    changes.append(f"BB{bid}: Propagated constant in '{node_to_str(instr)}'")
                    instr.rvalue = new_rvalue
            elif isinstance(instr, c_ast.Decl) and instr.init is not None:
                new_init = propagate_in_expr(instr.init, env)
                if expr_to_str(new_init) != expr_to_str(instr.init):
                    changes.append(f"BB{bid}: Propagated constant in '{node_to_str(instr)}'")
                    instr.init = new_init
            # Update env: if this block defines a var, update env for subsequent instructions
            for var in get_defs(block):
                if (var, bid) in const_map:
                    env[var] = const_map[(var, bid)]
                elif var in env:
                    del env[var]

    return changes


def propagate_in_expr(node, env):
    """Replace ID nodes with constants where known."""
    if node is None:
        return None
    if isinstance(node, c_ast.ID) and node.name in env:
        return c_ast.Constant('int', env[node.name])
    if isinstance(node, c_ast.BinaryOp):
        new_node = copy.copy(node)
        new_node.left = propagate_in_expr(node.left, env)
        new_node.right = propagate_in_expr(node.right, env)
        return new_node
    return node


# ──────────────────────────────────────────────
#  Optimization 3: Dead Code Elimination
# ──────────────────────────────────────────────

def apply_dead_code_elimination(graph, exit_id):
    """
    Remove instructions that assign to dead variables.
    Uses Live Variable Analysis to determine liveness.
    """
    changes = []
    lva = LiveVariableAnalysis(graph, exit_id)
    blocks = {nid: data['block'] for nid, data in graph.nodes(data=True)}

    for bid, block in blocks.items():
        live_out = set(lva.OUT[bid])
        new_instructions = []
        for instr in reversed(block.instructions):
            assigned = None
            if isinstance(instr, c_ast.Assignment):
                assigned = expr_to_str(instr.lvalue)
            elif isinstance(instr, c_ast.Decl) and instr.init is not None:
                assigned = instr.name

            if assigned and assigned not in live_out:
                # This is a dead assignment — eliminate it
                changes.append(f"BB{bid}: Eliminated dead assignment '{node_to_str(instr)}'")
            else:
                new_instructions.append(instr)

            # Update liveness going backwards
            if assigned:
                live_out.discard(assigned)
            uses = set()
            _collect_uses(instr, uses)
            live_out |= uses

        block.instructions = list(reversed(new_instructions))

    return changes


# ──────────────────────────────────────────────
#  Optimization 4: Unreachable Code Removal
# ──────────────────────────────────────────────

def apply_unreachable_code_removal(graph, entry_id):
    """
    Remove CFG nodes that have no path from the ENTRY node.
    Uses BFS/DFS from entry to find all reachable nodes.
    """
    reachable = set(nx.descendants(graph, entry_id))
    reachable.add(entry_id)

    all_nodes = set(graph.nodes())
    unreachable = all_nodes - reachable

    changes = []
    for nid in unreachable:
        block = graph.nodes[nid]['block']
        changes.append(f"Removed unreachable block BB{nid} (label: {block.label or 'none'})")
        graph.remove_node(nid)

    return changes


# ═══════════════════════════════════════════════════════════════════════════════
#  Bonus 1: Loop detection + Loop-Invariant Code Motion (LICM)
# ═══════════════════════════════════════════════════════════════════════════════


def _cfg_reachable_forward(graph, entry_id):
    """All node IDs reachable from entry along successor edges (includes entry)."""
    if graph is None or entry_id not in graph:
        return set()
    return {entry_id} | set(nx.descendants(graph, entry_id))


def _build_immediate_dominators(graph, entry_id):
    """
    nx.immediate_dominators omits the start node from its map; we normalize so every
    reachable node has a chain back to entry (entry maps to itself).
    """
    reach = _cfg_reachable_forward(graph, entry_id)
    if not reach:
        return {}
    if len(reach) == 1:
        return {entry_id: entry_id}
    sub = graph.subgraph(reach).copy()
    try:
        idom = dict(nx.immediate_dominators(sub, entry_id))
    except Exception:
        return {}
    idom.setdefault(entry_id, entry_id)
    for n in reach:
        idom.setdefault(n, entry_id)
    return idom


def _dominates(idom, entry_id, v, u):
    """True if v dominates u (every path entry→u passes through v), using idom chain."""
    if not idom or u not in idom or v not in idom:
        return False
    if v == u:
        return True
    cur = u
    for _ in range(len(idom) + 4):
        if cur == v:
            return True
        if cur == entry_id:
            return v == entry_id
        nxt = idom.get(cur)
        if nxt is None or nxt == cur:
            return False
        cur = nxt
    return False


def _natural_loop_body(graph, header_id, tail_id):
    """
    Natural loop for back edge tail_id → header_id:
    {header} ∪ { nodes that can reach tail without passing through header }.
    """
    if graph is None or header_id not in graph or tail_id not in graph:
        return set()
    if tail_id == header_id:
        return {header_id}
    body = set()
    stack = [tail_id]
    while stack:
        n = stack.pop()
        if n == header_id or n in body:
            continue
        body.add(n)
        try:
            preds = list(graph.predecessors(n))
        except Exception:
            preds = []
        for p in preds:
            if p != header_id:
                stack.append(p)
    body.add(header_id)
    return body


def _instruction_contains_func_call(node):
    """True if any FuncCall appears in the AST subtree (side effects / unknown reads)."""
    if node is None:
        return False
    if isinstance(node, c_ast.FuncCall):
        return True
    try:
        for _, ch in node.children():
            if _instruction_contains_func_call(ch):
                return True
    except Exception:
        pass
    return False


def _licm_movable_instruction(instr):
    """Instructions LICM may legally move (no control flow, no calls, simple assigns)."""
    if instr is None:
        return False
    if isinstance(instr, (c_ast.If, c_ast.While, c_ast.For, c_ast.Return,
                          c_ast.Break, c_ast.Continue, c_ast.FuncCall)):
        return False
    if _instruction_contains_func_call(instr):
        return False
    if isinstance(instr, c_ast.Assignment):
        return getattr(instr, 'op', None) == '='
    if isinstance(instr, c_ast.Decl):
        return instr.init is not None
    return False


def _licm_lhs_names(instr):
    """Variable names defined by this instruction (best-effort)."""
    if isinstance(instr, c_ast.Decl) and instr.name:
        return {instr.name}
    if isinstance(instr, c_ast.Assignment) and getattr(instr, 'op', None) == '=':
        lv = instr.lvalue
        if isinstance(lv, c_ast.ID):
            return {lv.name}
        try:
            return {expr_to_str(lv)}
        except Exception:
            return set()
    return set()


def _licm_lhs_used_elsewhere_in_loop(loop_blocks, graph, instr, block_id):
    """If LHS is read by another instruction in the loop, hoisting may break semantics."""
    lhs = _licm_lhs_names(instr)
    if not lhs:
        return False
    for bid in loop_blocks:
        try:
            blk = graph.nodes[bid]['block']
        except Exception:
            continue
        inslist = getattr(blk, 'instructions', None) or []
        for other in inslist:
            if other is instr:
                continue
            uses = set()
            try:
                _collect_uses(other, uses)
            except Exception:
                continue
            if lhs & uses:
                return True
    return False


def _vars_defined_in_blocks(graph, block_ids):
    """Union of variables DEFined in any of the given blocks."""
    out = set()
    for bid in block_ids:
        try:
            blk = graph.nodes[bid]['block']
        except Exception:
            continue
        try:
            out |= get_defs(blk)
        except Exception:
            continue
    return out


def _licm_operands_ok(instr, vars_defined_in_loop):
    """All ID uses must avoid variables that are (re)defined anywhere inside the loop."""
    uses = set()
    try:
        _collect_uses(instr, uses)
    except Exception:
        return False
    for name in uses:
        if name in vars_defined_in_loop:
            return False
    return True


def _ensure_loop_preheader(graph, header_id, idom, entry_id, preheader_cache):
    """
    Insert a pre-header block so outside predecessors of the loop header bypass the latch.
    Back edges (header dominates predecessor) stay as predecessor→header.
    """
    if header_id in preheader_cache:
        return preheader_cache[header_id]
    try:
        preds = list(graph.predecessors(header_id))
    except Exception:
        preds = []
    outside = []
    for p in preds:
        if not _dominates(idom, entry_id, header_id, p):
            outside.append(p)
    if not outside:
        preheader_cache[header_id] = None
        return None

    ph = BasicBlock()
    ph.label = "LOOP_PREHEADER"
    try:
        graph.add_node(ph.id, block=ph)
    except Exception:
        preheader_cache[header_id] = None
        return None
    for p in outside:
        try:
            ed = graph.get_edge_data(p, header_id) or {}
            lab = ed.get('label', '')
            if graph.has_edge(p, header_id):
                graph.remove_edge(p, header_id)
            graph.add_edge(p, ph.id, label=lab)
        except Exception:
            continue
    try:
        graph.add_edge(ph.id, header_id, label='')
    except Exception:
        pass
    preheader_cache[header_id] = ph
    return ph


def apply_licm(graph, entry_block_id):
    """
    Detect natural loops via dominators (back edge: u→v with v dominating u).
    Hoist loop-invariant instructions into a freshly inserted pre-header.
    """
    changes = []
    if graph is None or graph.number_of_nodes() == 0:
        return changes
    if entry_block_id not in graph:
        return changes

    idom = _build_immediate_dominators(graph, entry_block_id)
    if not idom:
        return changes

    # Snapshot edges for loop discovery (graph may gain pre-headers later)
    try:
        edges = list(graph.edges())
    except Exception:
        return changes

    loops_by_header = {}
    for u, v in edges:
        if u == v:
            continue
        if u not in idom or v not in idom:
            continue
        if not _dominates(idom, entry_block_id, v, u):
            continue
        body = _natural_loop_body(graph, v, u)
        loops_by_header.setdefault(v, set()).update(body)

    if not loops_by_header:
        return changes

    # Inner loops first (smaller bodies) so pre-headers nest predictably
    ordered_headers = sorted(loops_by_header.keys(),
                             key=lambda h: len(loops_by_header[h]))

    preheader_cache = {}
    for header_id in ordered_headers:
        loop_blocks = set(loops_by_header.get(header_id, set()))
        if not loop_blocks:
            continue
        vars_in_loop = _vars_defined_in_blocks(graph, loop_blocks)

        ph = _ensure_loop_preheader(graph, header_id, idom, entry_block_id, preheader_cache)
        if ph is None:
            continue

        moves = []
        for bid in sorted(loop_blocks):
            try:
                blk = graph.nodes[bid]['block']
            except Exception:
                continue
            instrs = getattr(blk, 'instructions', None)
            if not instrs:
                continue
            for idx, instr in enumerate(list(instrs)):
                if not _licm_movable_instruction(instr):
                    continue
                if _licm_lhs_used_elsewhere_in_loop(loop_blocks, graph, instr, bid):
                    continue
                if not _licm_operands_ok(instr, vars_in_loop):
                    continue
                moves.append((bid, idx, instr))

        if not moves:
            continue

        moves.sort(key=lambda t: (t[0], t[1]), reverse=True)
        for bid, idx, instr in moves:
            try:
                blk = graph.nodes[bid]['block']
                lst = blk.instructions
                if idx >= len(lst) or lst[idx] is not instr:
                    continue
                s = node_to_str(instr)
                lst.pop(idx)
                ph_blk = graph.nodes[ph.id]['block']
                ph_blk.instructions.append(instr)
                changes.append(
                    f"Loop BB{header_id}: hoisted '{s}' to pre-header BB{ph.id}"
                )
            except Exception:
                continue

    return changes


# ═══════════════════════════════════════════════════════════════════════════════
#  Bonus 2: Flow-sensitive taint analysis (forward worklist)
# ═══════════════════════════════════════════════════════════════════════════════

TAINT_SOURCE_FUNCS = {'scanf', 'gets', 'fgets', 'read', 'getchar', 'recv'}
TAINT_SINK_FUNCS = {
    'system', 'exec', 'execve', 'printf', 'sprintf', 'fprintf',
    'strcpy', 'strcat', 'memcpy',
}
TAINT_SANITIZER_FUNCS = {'atoi', 'strtol', 'strlen', 'isdigit', 'isalpha', 'bounds_check'}


def _func_call_name(node):
    if not isinstance(node, c_ast.FuncCall) or node.name is None:
        return None
    if isinstance(node.name, c_ast.ID):
        return node.name.name
    try:
        s = expr_to_str(node.name)
        return s.split('(')[0].strip() if s else None
    except Exception:
        return None


def _collect_taint_stores_from_args(expr_list, names_out):
    """Best-effort: memory locations written by scanf-like calls (&x, bare buffer ids)."""
    if not expr_list:
        return
    for arg in expr_list:
        _taint_write_targets_from_expr(arg, names_out)


def _taint_write_targets_from_expr(node, names_out):
    if node is None:
        return
    if isinstance(node, c_ast.UnaryOp) and node.op in ('&',):
        e = node.expr
        if isinstance(e, c_ast.ID):
            names_out.add(e.name)
        else:
            _taint_write_targets_from_expr(e, names_out)
        return
    if isinstance(node, c_ast.ID):
        names_out.add(node.name)
        return
    try:
        for _, ch in node.children():
            _taint_write_targets_from_expr(ch, names_out)
    except Exception:
        return


def _collect_uses_non_constant(node, uses_out):
    """Variable names read by node; skips traversing into nested Decls conservatively."""
    if node is None:
        return
    if isinstance(node, c_ast.Constant):
        return
    if isinstance(node, c_ast.ID):
        uses_out.add(node.name)
        return
    if isinstance(node, c_ast.FuncCall):
        if node.args:
            for a in node.args.exprs:
                _collect_uses_non_constant(a, uses_out)
        try:
            _collect_uses_non_constant(node.name, uses_out)
        except Exception:
            pass
        return
    try:
        for _, ch in node.children():
            _collect_uses_non_constant(ch, uses_out)
    except Exception:
        return


def _taint_targets_in_same_instruction(instr, source_names):
    """Decl/Assignment in the same AST node that directly receive a source call."""
    out = set(source_names)
    if isinstance(instr, c_ast.Assignment) and isinstance(instr.rvalue, c_ast.FuncCall):
        nm = _func_call_name(instr.rvalue)
        if nm in TAINT_SOURCE_FUNCS:
            for lhs in _licm_lhs_names(instr):
                out.add(lhs)
    if isinstance(instr, c_ast.Decl) and isinstance(instr.init, c_ast.FuncCall):
        nm = _func_call_name(instr.init)
        if nm in TAINT_SOURCE_FUNCS and instr.name:
            out.add(instr.name)
    return out


def _taint_transfer_instruction(instr, taint_set):
    """
    Flow-sensitive one-step transfer: kill defs, gen from uses/calls.
    Returns a list of (sink_name, tainted_var) warnings for this instruction.
    """
    warns = []
    if instr is None:
        return warns

    if isinstance(instr, c_ast.FuncCall):
        fname = _func_call_name(instr)
        if fname in TAINT_SOURCE_FUNCS and instr.args:
            new_t = set()
            _collect_taint_stores_from_args(instr.args.exprs, new_t)
            new_t |= _taint_targets_in_same_instruction(instr, new_t)
            taint_set |= new_t
        if fname in TAINT_SINK_FUNCS and instr.args:
            args_uses = set()
            _collect_uses_non_constant(instr.args, args_uses)
            for v in args_uses:
                if v in taint_set:
                    warns.append((fname, v))
        return warns

    if isinstance(instr, c_ast.Assignment):
        lhs = _licm_lhs_names(instr)
        for n in lhs:
            taint_set.discard(n)
        rv = instr.rvalue
        uses = set()
        _collect_uses_non_constant(rv, uses)
        if isinstance(rv, c_ast.FuncCall):
            callee = _func_call_name(rv)
            if callee in TAINT_SINK_FUNCS and rv.args:
                au = set()
                _collect_uses_non_consta
                nt(rv.args, au)
                for v in au:
                    if v in taint_set:
                        warns.append((callee, v))
            if callee in TAINT_SANITIZER_FUNCS:
                return warns
            if callee in TAINT_SOURCE_FUNCS and rv.args:
                extra = set()
                _collect_taint_stores_from_args(rv.args.exprs, extra)
                taint_set |= lhs | extra
                return warns
        if uses & taint_set:
            taint_set |= lhs
        return warns

    if isinstance(instr, c_ast.Decl):
        if instr.name:
            taint_set.discard(instr.name)
        if instr.init is None:
            return warns
        uses = set()
        _collect_uses_non_constant(instr.init, uses)
        if isinstance(instr.init, c_ast.FuncCall):
            callee = _func_call_name(instr.init)
            if callee in TAINT_SINK_FUNCS and instr.init.args:
                au = set()
                _collect_uses_non_constant(instr.init.args, au)
                for v in au:
                    if v in taint_set:
                        warns.append((callee, v))
            if callee in TAINT_SANITIZER_FUNCS:
                return warns
            if callee in TAINT_SOURCE_FUNCS and instr.init.args:
                extra = set()
                _collect_taint_stores_from_args(instr.init.args.exprs, extra)
                if instr.name:
                    taint_set.add(instr.name)
                taint_set |= extra
                return warns
        if uses & taint_set and instr.name:
            taint_set.add(instr.name)
        return warns

    if isinstance(instr, c_ast.UnaryOp) and instr.op in ('p++', 'p--', '++', '--'):
        return warns

    if isinstance(instr, c_ast.If):
        return warns

    return warns


def _taint_transfer_block(block, t_in):
    """Sequential composition inside one basic block."""
    tset = set(t_in)
    warns = []
    for instr in getattr(block, 'instructions', None) or []:
        warns.extend(_taint_transfer_instruction(instr, tset))
    return tset, warns


def apply_taint_analysis(graph, entry_block_id):
    """
    Forward may-taint analysis with IN/OUT sets per block (worklist, flow-sensitive
    transfer inside each block).
    """
    issues = []
    if graph is None or graph.number_of_nodes() == 0:
        return issues
    if entry_block_id not in graph:
        return issues

    blocks = {}
    for nid, data in graph.nodes(data=True):
        blk = data.get('block')
        if blk is not None:
            blocks[nid] = blk

    if not blocks:
        return issues

    IN = {bid: set() for bid in blocks}
    OUT = {bid: set() for bid in blocks}
    worklist = list(blocks.keys())
    seen_warn = set()

    while worklist:
        bid = worklist.pop(0)
        block = blocks[bid]
        new_in = set()
        try:
            preds = list(graph.predecessors(bid))
        except Exception:
            preds = []
        for p in preds:
            new_in |= OUT.get(p, set())

        in_changed = new_in != IN[bid]
        IN[bid] = new_in
        out_new, local_warns = _taint_transfer_block(block, new_in)
        out_changed = out_new != OUT[bid]
        OUT[bid] = out_new

        if in_changed or out_changed:
            try:
                for s in graph.successors(bid):
                    if s not in worklist:
                        worklist.append(s)
            except Exception:
                pass

        for sink_name, var in local_warns:
            key = (bid, var, sink_name)
            if key in seen_warn:
                continue
            seen_warn.add(key)
            issues.append({
                'block': f'BB{bid}',
                'variable': var,
                'sink': sink_name,
                'issue': 'Tainted data reaches sink',
            })

    return issues


# ═══════════════════════════════════════════════════════════════════════════════
#  Bonus 3: Local common subexpression elimination (CSE)
# ═══════════════════════════════════════════════════════════════════════════════


def get_defs_for_instruction(instr):
    """DEF variables for a single instruction (used by CSE invalidation)."""
    if isinstance(instr, c_ast.Decl) and instr.name and instr.init is not None:
        return {instr.name}
    if isinstance(instr, c_ast.Assignment):
        try:
            if isinstance(instr.lvalue, c_ast.ID):
                return {instr.lvalue.name}
            return {expr_to_str(instr.lvalue)}
        except Exception:
            return set()
    if isinstance(instr, c_ast.UnaryOp) and instr.op in ('p++', 'p--', '++', '--'):
        try:
            return {expr_to_str(instr.expr)}
        except Exception:
            return set()
    return set()


def _cse_collect_declared_names(graph):
    names = set()
    for _, data in graph.nodes(data=True):
        blk = data.get('block')
        if blk is None:
            continue
        for ins in getattr(blk, 'instructions', None) or []:
            if isinstance(ins, c_ast.Decl) and ins.name:
                names.add(ins.name)
            if isinstance(ins, c_ast.Assignment):
                try:
                    if isinstance(ins.lvalue, c_ast.ID):
                        names.add(ins.lvalue.name)
                    else:
                        names.add(expr_to_str(ins.lvalue))
                except Exception:
                    pass
    return names


def _cse_next_temp_name(used_names, counter_holder):
    while True:
        name = f"_cse_{counter_holder[0]}"
        counter_holder[0] += 1
        if name not in used_names:
            used_names.add(name)
            return name


def _cse_make_int_decl(tmp_name, init_expr):
    """Minimal pycparser Decl: int tmp = init_expr; (matches current pycparser AST shapes)."""
    inner = c_ast.IdentifierType(['int'])
    typ = c_ast.TypeDecl(tmp_name, [], None, inner)
    return c_ast.Decl(
        tmp_name,
        [],
        None,
        [],
        [],
        typ,
        init_expr,
        None,
    )


def _cse_top_binary(node):
    if isinstance(node, c_ast.Assignment) and isinstance(node.rvalue, c_ast.BinaryOp):
        return node.rvalue
    if isinstance(node, c_ast.Decl) and isinstance(node.init, c_ast.BinaryOp):
        return node.init
    return None


def _cse_replace_top_binary(parent_instr, tmp_id_node):
    if isinstance(parent_instr, c_ast.Assignment):
        parent_instr.rvalue = tmp_id_node
    elif isinstance(parent_instr, c_ast.Decl):
        parent_instr.init = tmp_id_node


def _cse_find_first_redundant_pair(instrs):
    """
    Scan the block once; return (first_idx, second_idx, expr_str, bop_copy)
    for the earliest redundant top-level BinaryOp, or None.
    """
    if not instrs:
        return None
    last_write = {}
    first_occ = {}

    for i, instr in enumerate(instrs):
        bop = _cse_top_binary(instr)
        if isinstance(bop, c_ast.BinaryOp):
            try:
                key = (bop.op, expr_to_str(bop))
                expr_s = expr_to_str(bop)
            except Exception:
                key = None
                expr_s = ''
            if key is not None:
                uses = set()
                try:
                    _collect_uses(bop, uses)
                except Exception:
                    uses = set()
                if key in first_occ:
                    fi = first_occ[key]
                    if all(last_write.get(u, -1) <= fi for u in uses):
                        first_bop = _cse_top_binary(instrs[fi])
                        if isinstance(first_bop, c_ast.BinaryOp):
                            return fi, i, expr_s, copy.copy(first_bop)
                else:
                    first_occ[key] = i

        for v in get_defs_for_instruction(instr):
            last_write[v] = i
    return None


def apply_cse(graph):
    """
    Intra-block CSE: repeated identical top-level BinaryOp assignments/decl inits
    become a shared temp (inserted as Decl before the first occurrence).
    """
    changes = []
    if graph is None or graph.number_of_nodes() == 0:
        return changes

    used_names = _cse_collect_declared_names(graph)
    counter = [0]

    for nid, data in graph.nodes(data=True):
        blk = data.get('block')
        if blk is None:
            continue
        instrs = getattr(blk, 'instructions', None)
        if not instrs:
            continue

        while True:
            pair = _cse_find_first_redundant_pair(instrs)
            if pair is None:
                break
            fi, si, expr_s, bop_copy = pair
            tmp = _cse_next_temp_name(used_names, counter)
            decl = _cse_make_int_decl(tmp, bop_copy)
            instrs.insert(fi, decl)
            new_fi = fi + 1
            new_si = si + 1 if si > fi else si
            if new_fi >= len(instrs) or new_si >= len(instrs):
                break
            first_parent = instrs[new_fi]
            second_parent = instrs[new_si]
            tid = c_ast.ID(tmp)
            _cse_replace_top_binary(first_parent, copy.copy(tid))
            _cse_replace_top_binary(second_parent, copy.copy(tid))
            changes.append(
                f"BB{nid}: CSE eliminated '{expr_s}', replaced with '{tmp}'"
            )

    return changes
