

import pycparser
from pycparser import c_ast
import networkx as nx
from collections import defaultdict


class BasicBlock:
    _id_counter = 0

    def __init__(self):
        BasicBlock._id_counter += 1
        self.id = BasicBlock._id_counter
        self.instructions = []   # list of AST nodes
        self.label = None        # optional label name

    def add_instruction(self, node):
        self.instructions.append(node)

    def __repr__(self):
        return f"BB{self.id}"

    def display_name(self):
        instrs = []
        for node in self.instructions:
            instrs.append(node_to_str(node))
        return "\n".join(instrs) if instrs else "(empty)"


def node_to_str(node):
    if node is None:
        return ""
    if isinstance(node, c_ast.Decl):
        if node.init is not None:
            return f"{node.name} = {expr_to_str(node.init)}"
        return f"decl {node.name}"
    if isinstance(node, c_ast.Assignment):
        return f"{expr_to_str(node.lvalue)} {node.op} {expr_to_str(node.rvalue)}"
    if isinstance(node, c_ast.Return):
        return f"return {expr_to_str(node.expr)}"
    if isinstance(node, c_ast.FuncCall):
        args = ""
        if node.args:
            args = ", ".join(expr_to_str(a) for a in node.args.exprs)
        return f"{expr_to_str(node.name)}({args})"
    if isinstance(node, c_ast.If):
        return f"if ({expr_to_str(node.cond)})"
    if isinstance(node, c_ast.While):
        return f"while ({expr_to_str(node.cond)})"
    if isinstance(node, c_ast.For):
        return f"for (...; {expr_to_str(node.cond)}; ...)"
    if isinstance(node, c_ast.UnaryOp):
        return expr_to_str(node)
    return type(node).__name__


def expr_to_str(node):
    if node is None:
        return ""
    if isinstance(node, c_ast.Constant):
        return node.value
    if isinstance(node, c_ast.ID):
        return node.name
    if isinstance(node, c_ast.BinaryOp):
        return f"({expr_to_str(node.left)} {node.op} {expr_to_str(node.right)})"
    if isinstance(node, c_ast.UnaryOp):
        if node.op in ('p++', 'p--'):
            return f"{expr_to_str(node.expr)}{node.op[1:]}"
        return f"{node.op}{expr_to_str(node.expr)}"
    if isinstance(node, c_ast.Assignment):
        return f"{expr_to_str(node.lvalue)} {node.op} {expr_to_str(node.rvalue)}"
    if isinstance(node, c_ast.FuncCall):
        args = ""
        if node.args:
            args = ", ".join(expr_to_str(a) for a in node.args.exprs)
        return f"{expr_to_str(node.name)}({args})"
    if isinstance(node, c_ast.ArrayRef):
        return f"{expr_to_str(node.name)}[{expr_to_str(node.subscript)}]"
    if isinstance(node, c_ast.StructRef):
        return f"{expr_to_str(node.name)}{node.type}{expr_to_str(node.field)}"
    if isinstance(node, c_ast.Cast):
        return expr_to_str(node.expr)
    if isinstance(node, c_ast.TernaryOp):
        return f"({expr_to_str(node.cond)} ? {expr_to_str(node.iftrue)} : {expr_to_str(node.iffalse)})"
    return type(node).__name__


class CFGBuilder(c_ast.NodeVisitor):


    def __init__(self):
        self.graph = nx.DiGraph()
        self.current_block = None
        self.entry_block = None
        self.exit_block = None
        # For break/continue support
        self.loop_exit_stack = []
        self.loop_continue_stack = []

    def new_block(self):
        bb = BasicBlock()
        self.graph.add_node(bb.id, block=bb)
        return bb

    def add_edge(self, src, dst, label=""):
        if src and dst:
            self.graph.add_edge(src.id, dst.id, label=label)

    def build(self, func_def):
        """Build CFG for a single function."""
        BasicBlock._id_counter = 0
        self.graph = nx.DiGraph()
        self.entry_block = self.new_block()
        self.entry_block.label = "ENTRY"
        self.exit_block = self.new_block()
        self.exit_block.label = "EXIT"
        self.current_block = self.entry_block


        self.visit(func_def.body)

        if self.current_block and self.current_block != self.exit_block:
            self.add_edge(self.current_block, self.exit_block)

        return self.graph, self.entry_block, self.exit_block

    def visit_Compound(self, node):
        if node.block_items:
            for item in node.block_items:
                self.visit(item)

    def visit_Decl(self, node):
        self.current_block.add_instruction(node)

    def visit_Assignment(self, node):
        self.current_block.add_instruction(node)

    def visit_FuncCall(self, node):
        self.current_block.add_instruction(node)

    def visit_UnaryOp(self, node):
        self.current_block.add_instruction(node)

    def visit_Return(self, node):
        self.current_block.add_instruction(node)
        self.add_edge(self.current_block, self.exit_block)

        dead = self.new_block()
        self.current_block = dead

    def visit_If(self, node):

        cond_block = self.current_block
        cond_block.add_instruction(node)


        true_block = self.new_block()
        true_block.label = "TRUE"
        self.add_edge(cond_block, true_block, label="True")
        self.current_block = true_block
        self.visit(node.iftrue)
        true_end = self.current_block

        false_block = self.new_block()
        false_block.label = "FALSE"
        self.add_edge(cond_block, false_block, label="False")
        self.current_block = false_block
        if node.iffalse:
            self.visit(node.iffalse)
        false_end = self.current_block


        merge_block = self.new_block()
        merge_block.label = "MERGE"
        self.add_edge(true_end, merge_block)
        self.add_edge(false_end, merge_block)
        self.current_block = merge_block

    def visit_While(self, node):

        header = self.new_block()
        header.label = "WHILE_COND"
        header.add_instruction(node)
        self.add_edge(self.current_block, header)


        body = self.new_block()
        body.label = "WHILE_BODY"
        self.add_edge(header, body, label="True")

        exit_block = self.new_block()
        exit_block.label = "WHILE_EXIT"
        self.add_edge(header, exit_block, label="False")

        self.loop_exit_stack.append(exit_block)
        self.loop_continue_stack.append(header)

        self.current_block = body
        self.visit(node.stmt)
        self.add_edge(self.current_block, header) 

        self.loop_exit_stack.pop()
        self.loop_continue_stack.pop()

        self.current_block = exit_block

    def visit_For(self, node):

        if node.init:
            self.current_block.add_instruction(node.init)

        header = self.new_block()
        header.label = "FOR_COND"
        header.add_instruction(node)
        self.add_edge(self.current_block, header)


        body = self.new_block()
        body.label = "FOR_BODY"
        self.add_edge(header, body, label="True")


        exit_block = self.new_block()
        exit_block.label = "FOR_EXIT"
        self.add_edge(header, exit_block, label="False")


        incr_block = self.new_block()
        incr_block.label = "FOR_INCR"
        if node.next:
            incr_block.add_instruction(node.next)

        self.loop_exit_stack.append(exit_block)
        self.loop_continue_stack.append(incr_block)

        self.current_block = body
        self.visit(node.stmt)
        self.add_edge(self.current_block, incr_block)
        self.add_edge(incr_block, header)

        self.loop_exit_stack.pop()
        self.loop_continue_stack.pop()

        self.current_block = exit_block

    def visit_Break(self, node):
        if self.loop_exit_stack:
            self.add_edge(self.current_block, self.loop_exit_stack[-1])
        dead = self.new_block()
        self.current_block = dead

    def visit_Continue(self, node):
        if self.loop_continue_stack:
            self.add_edge(self.current_block, self.loop_continue_stack[-1])
        dead = self.new_block()
        self.current_block = dead
