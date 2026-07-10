"""
Phase 2: Static Analysis
Implements:
  1. Reaching Definitions Analysis  -> finds uninitialized variables
  2. Live Variable Analysis          -> finds dead assignments
"""

from pycparser import c_ast
from cfg_builder import node_to_str, expr_to_str


# ─────────────────────────────────────────────
#  Helpers: extract DEF and USE sets from a BB
# ─────────────────────────────────────────────

def get_defs(block):
    """Return set of variables DEFINED (assigned) in this block."""
    defs = set()
    for node in block.instructions:
        if isinstance(node, c_ast.Decl) and node.init is not None:
            defs.add(node.name)
        elif isinstance(node, c_ast.Assignment):
            name = expr_to_str(node.lvalue)
            defs.add(name)
        elif isinstance(node, c_ast.UnaryOp) and node.op in ('p++', 'p--', '++', '--'):
            defs.add(expr_to_str(node.expr))
    return defs


def get_uses(block):
    """Return set of variables USED (read) in this block."""
    uses = set()
    for node in block.instructions:
        _collect_uses(node, uses)
    return uses


def _collect_uses(node, uses):
    """Recursively collect variable reads."""
    if node is None:
        return
    if isinstance(node, c_ast.ID):
        uses.add(node.name)
        return
    if isinstance(node, c_ast.Decl):
        # The declared name itself is a def, not a use — only the init is a use
        _collect_uses(node.init, uses)
        return
    if isinstance(node, c_ast.Assignment):
        _collect_uses(node.rvalue, uses)
        # lvalue: if array ref or struct, parts are uses
        if not isinstance(node.lvalue, c_ast.ID):
            _collect_uses(node.lvalue, uses)
        return
    for _, child in node.children():
        _collect_uses(child, uses)


# ─────────────────────────────────────────────
#  Analysis 1: Reaching Definitions
# ─────────────────────────────────────────────

class ReachingDefinitions:
    """
    For every program point, compute which definitions (variable assignments)
    REACH that point — i.e., have been executed and not subsequently overwritten.

    Each "definition" is represented as a tuple: (variable_name, block_id)

    Transfer function for a block B:
        OUT[B] = GEN[B] ∪ (IN[B] − KILL[B])
    where:
        GEN[B]  = definitions created in B
        KILL[B] = all other definitions of the same variable

    Fixed-point iteration (forward dataflow):
        IN[B]  = ∪ OUT[P]  for all predecessors P of B
    """

    def __init__(self, graph, entry_id, predefined_vars=None):
        self.graph = graph
        self.entry_id = entry_id
        # predefined_vars: function parameters, already initialized by the caller
        self.predefined_vars = predefined_vars or set()
        self.IN = {}
        self.OUT = {}
        self._all_defs = set()
        self._run()

    def _run(self):
        graph = self.graph
        blocks = {nid: data['block'] for nid, data in graph.nodes(data=True)}

        # Collect all definitions in the program
        for bid, block in blocks.items():
            for var in get_defs(block):
                self._all_defs.add((var, bid))

        # GEN and KILL per block
        gen = {}
        kill = {}
        for bid, block in blocks.items():
            g = set()
            for var in get_defs(block):
                g.add((var, bid))
            gen[bid] = g
            # KILL = all definitions of the same variables defined elsewhere
            k = set()
            for (var, def_bid) in self._all_defs:
                if def_bid != bid and var in get_defs(block):
                    k.add((var, def_bid))
            kill[bid] = k

        # Initialize
        # Seed ENTRY block: treat function parameters as pre-defined at entry
        # so they are never reported as uninitialized
        param_defs = {(var, self.entry_id) for var in self.predefined_vars}
        for bid in blocks:
            self.IN[bid] = set()
            self.OUT[bid] = set(gen[bid])
        # Add param defs into entry OUT so they propagate forward
        self.OUT[self.entry_id] |= param_defs
        self._all_defs |= param_defs

        # Worklist fixed-point iteration
        worklist = list(blocks.keys())
        while worklist:
            bid = worklist.pop(0)
            # IN[B] = union of OUT[P] for all predecessors
            in_set = set()
            for pred in graph.predecessors(bid):
                in_set |= self.OUT[pred]
            self.IN[bid] = in_set

            new_out = gen[bid] | (in_set - kill[bid])
            if new_out != self.OUT[bid]:
                self.OUT[bid] = new_out
                for succ in graph.successors(bid):
                    if succ not in worklist:
                        worklist.append(succ)

    def find_uninitialized_uses(self, ignore_vars=None):
        """
        Report variables that are USED in a block but have NO reaching definition.
        These are potentially uninitialized variables — a real bug!
        ignore_vars: set of variable names to skip (e.g. function parameters)
        """
        ignore = (ignore_vars or set()) | self.predefined_vars
        issues = []
        graph = self.graph
        blocks = {nid: data['block'] for nid, data in graph.nodes(data=True)}

        for bid, block in blocks.items():
            uses = get_uses(block)
            defined_vars = {var for (var, _) in self.IN[bid]}
            for var in uses:
                if var not in defined_vars and var not in ignore:
                    issues.append({
                        'block': f"BB{bid}",
                        'variable': var,
                        'issue': 'Possibly uninitialized variable use'
                    })
        return issues


# ─────────────────────────────────────────────
#  Analysis 2: Live Variable Analysis
# ─────────────────────────────────────────────

class LiveVariableAnalysis:
    """
    A variable is LIVE at a point if its current value will be READ
    at some point in the future before being overwritten.

    Transfer function for a block B (BACKWARD dataflow):
        IN[B] = USE[B] ∪ (OUT[B] − DEF[B])
    where:
        USE[B] = variables read in B before any write
        DEF[B] = variables written in B

    Fixed-point iteration (backward):
        OUT[B] = ∪ IN[S]  for all successors S of B
    """

    def __init__(self, graph, exit_id):
        self.graph = graph
        self.exit_id = exit_id
        self.IN = {}    # block_id -> set of variable names
        self.OUT = {}   # block_id -> set of variable names
        self._run()

    def _run(self):
        graph = self.graph
        blocks = {nid: data['block'] for nid, data in graph.nodes(data=True)}

        use = {bid: get_uses(block) for bid, block in blocks.items()}
        defn = {bid: get_defs(block) for bid, block in blocks.items()}

        # Initialize
        for bid in blocks:
            self.IN[bid] = set(use[bid])
            self.OUT[bid] = set()

        # Worklist (backward)
        worklist = list(blocks.keys())
        while worklist:
            bid = worklist.pop(0)
            # OUT[B] = union of IN[S] for all successors
            out_set = set()
            for succ in graph.successors(bid):
                out_set |= self.IN[succ]
            self.OUT[bid] = out_set

            new_in = use[bid] | (out_set - defn[bid])
            if new_in != self.IN[bid]:
                self.IN[bid] = new_in
                for pred in graph.predecessors(bid):
                    if pred not in worklist:
                        worklist.append(pred)

    def find_dead_assignments(self):
        """
        A variable is DEAD at the point of assignment if it is NOT live after
        the assignment. That assignment can be eliminated.
        """
        issues = []
        graph = self.graph
        blocks = {nid: data['block'] for nid, data in graph.nodes(data=True)}

        for bid, block in blocks.items():
            live_out = set(self.OUT[bid])
            # Simulate backwards through the block's instructions
            # to find assignments to dead variables
            for node in reversed(block.instructions):
                assigned = None
                if isinstance(node, c_ast.Assignment):
                    assigned = expr_to_str(node.lvalue)
                elif isinstance(node, c_ast.Decl) and node.init is not None:
                    assigned = node.name

                if assigned and assigned not in live_out:
                    issues.append({
                        'block': f"BB{bid}",
                        'instruction': node_to_str(node),
                        'variable': assigned,
                        'issue': 'Dead assignment (value never used after this point)'
                    })

                # Update live set going backwards
                if assigned:
                    live_out.discard(assigned)
                uses = set()
                _collect_uses_for_lva(node, uses, assigned)
                live_out |= uses

        return issues


def _collect_uses_for_lva(node, uses, skip_lvalue_name=None):
    """Collect uses for LVA, skipping the lvalue name itself."""
    from pycparser import c_ast as ast
    if node is None:
        return
    if isinstance(node, ast.Assignment):
        _collect_uses(node.rvalue, uses)
        if not isinstance(node.lvalue, ast.ID):
            _collect_uses(node.lvalue, uses)
        return
    _collect_uses(node, uses)


#End of file!