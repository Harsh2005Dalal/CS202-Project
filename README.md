Programming Paradigms And pragmatics Course project CS202 

Made By - 
Tanmay Gupta
Harsh Dalal
Tanish Jain 
Rhydam Sharma
Dhaval Jain

# C to Optimized CFG — Project README

## What This Project Does

This tool takes raw C code and transforms it through 3 phases:

```
C Source Code
     ↓  [pycparser]
  AST (Abstract Syntax Tree)
     ↓  [CFGBuilder]
  CFG (Control Flow Graph with Basic Blocks)
     ↓  [ReachingDefinitions + LiveVariableAnalysis]
  Static Analysis Results (bugs found!)
     ↓  [Optimizations]
  Optimized CFG (dead code removed, constants folded)
     ↓  [Graphviz]
  Visual PNG diagrams + Text Report
```

---

## Project Structure

```
cfg_project/
├── main.py              ← Entry point: run this!
├── cfg_builder.py       ← Phase 1: C code → Basic Blocks → CFG
├── analysis.py          ← Phase 2: Reaching Definitions + Live Variable Analysis
├── optimizations.py     ← Phase 3: 4 optimizations
├── visualize.py         ← DOT file generation + Graphviz rendering
├── examples/
│   ├── example1.c       ← Constant folding + dead assignment
│   ├── example2.c       ← if/else, while, for loops
│   └── example3.c       ← Uninitialized variable bug + constant heavy
└── output/              ← Generated PNGs, DOT files, reports
```

---

## How to Run

### Install dependencies (once)
```bash
pip install pycparser networkx
sudo apt install graphviz        # Linux
# OR: brew install graphviz      # macOS
```

### Run on a C file
```bash
python main.py examples/example1.c
python main.py examples/example2.c
python main.py examples/example3.c
python main.py your_own_file.c --output my_results
```

### Outputs (in `output/` folder)
- `funcname_before.png` — CFG before optimizations
- `funcname_after.png`  — CFG after optimizations
- `funcname_report.txt` — Full analysis report
- `funcname_before.dot` / `_after.dot` — Raw Graphviz source

---

## Phase-by-Phase Explanation

### Phase 1: C → CFG (cfg_builder.py)

**What is a parser?**
C code is just text. A parser reads that text and converts it into a tree structure called an AST (Abstract Syntax Tree). We use `pycparser` (a Python library) instead of writing our own parser from scratch.

**What is an AST?**
For `x = 3 + 5`, the AST looks like:
```
Assignment
├── lvalue: ID("x")
└── rvalue: BinaryOp("+")
            ├── Constant("3")
            └── Constant("5")
```

**What is a Basic Block?**
A Basic Block is a straight-line sequence of code with:
- ONE entry point (no jumps into the middle)
- ONE exit point (only the last instruction can jump)

For example, `int x = 5; int y = x + 1; return y;` is one Basic Block.
An `if` statement splits the flow into multiple Basic Blocks.

**What is a CFG?**
A Control Flow Graph is a directed graph where:
- **Nodes** = Basic Blocks
- **Edges** = possible execution paths (if True → block A, if False → block B)

The `CFGBuilder` class walks the AST using the Visitor pattern and creates blocks for each control structure:
- `if` → creates 4 blocks: condition, true-branch, false-branch, merge
- `while` → creates 3 blocks: condition, body, exit (with a back-edge for the loop)
- `for` → creates 4 blocks: condition, body, increment, exit

---

### Phase 2: Static Analysis (analysis.py)

#### Reaching Definitions Analysis

**The question it answers:** "For variable `x` at this line — which previous assignments to `x` could have set its value?"

**How it works (Dataflow Analysis):**

For each Basic Block B, we compute:
- `GEN[B]` = definitions created in B (e.g., `x = 5` in block B → generates `(x, B)`)
- `KILL[B]` = all other definitions of the same variable elsewhere in the program
- `OUT[B] = GEN[B] ∪ (IN[B] - KILL[B])` — definitions that exit B
- `IN[B]  = ∪ OUT[P]` for all predecessors P — definitions entering B

This is a **forward** analysis (follows execution direction). We iterate until nothing changes (fixed-point).

**Bug detection:** If a variable is *used* in block B but has NO reaching definition in `IN[B]`, it's possibly uninitialized!

#### Live Variable Analysis

**The question it answers:** "After this assignment to `x` — will `x` ever be read before being overwritten?"

**How it works:**

For each Basic Block B:
- `USE[B]` = variables read in B before any write
- `DEF[B]` = variables written in B
- `IN[B]  = USE[B] ∪ (OUT[B] - DEF[B])` — variables live entering B
- `OUT[B] = ∪ IN[S]` for all successors S — variables live exiting B

This is a **backward** analysis (follows execution in reverse). Also iterates to fixed-point.

**Dead code detection:** If variable `x` is assigned in block B, but `x ∉ OUT[B]`, that assignment is dead (the value is never used).

---

### Phase 3: Optimizations (optimizations.py)

#### 1. Constant Folding
Computes arithmetic at compile time.

`x = 3 + 5` → `x = 8`

We walk the AST and whenever we see a `BinaryOp` with two `Constant` children, we evaluate it in Python and replace the whole expression with a single constant.

#### 2. Constant Propagation
Uses Reaching Definitions to find variables that always have the same constant value reaching a use, and replaces the variable with the constant.

```
x = 10        ← definition of x (constant 10)
y = x + 1     ← x is replaced with 10 → y = 10 + 1
              ← then constant folding turns this into y = 11
```

#### 3. Dead Code Elimination
Uses Live Variable Analysis. Any assignment where the variable is NOT in the live-out set of the block gets removed — it can never affect the program's output.

```
z = 99;    ← z is never read again → ELIMINATED
return y;  ← y is live (returned) → KEPT
```

#### 4. Unreachable Code Removal
Runs BFS/DFS from the ENTRY node. Any node not reachable from ENTRY is dead code and gets removed from the CFG graph entirely.

---

## Key Libraries Used

| Library | Purpose |
|---------|---------|
| `pycparser` | Parses C source code into an AST (no need to write a C parser!) |
| `networkx` | Represents the CFG as a directed graph, runs graph algorithms |
| `graphviz (dot)` | Renders the CFG graph into pretty PNG images |

---

## Example Output

Running `python main.py examples/example1.c` on:
```c
int compute(int n) {
    int x = 3 + 5;   // constant folding: → x = 8
    int y = x * 2;   // constant propagation: → y = 16
    int z = 99;       // dead assignment: z never used
    return y;
}
```

**Phase 2 finds:**
- Dead assignment: `z = 99` (z is never live after this point)

**Phase 3 does:**
- Constant Folding: `3 + 5` → `8`
- Constant Propagation: replaces `x` with `8` in `y = x * 2`
- Dead Code Elimination: removes `z = 99`
- Unreachable Code: removes post-return dead block
