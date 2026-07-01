"""
Visualization: Export CFG as Graphviz DOT and render to PNG/PDF
"""

import os
import networkx as nx


def export_dot(graph, title="CFG", filename="cfg.dot"):
    """Export the CFG as a Graphviz DOT file."""
    lines = [f'digraph "{title}" {{']
    lines.append('  graph [fontname="Helvetica", rankdir=TB];')
    lines.append('  node [shape=box, fontname="Courier", fontsize=10, style=filled, fillcolor=lightyellow];')
    lines.append('  edge [fontname="Helvetica", fontsize=9];')

    for nid, data in graph.nodes(data=True):
        block = data['block']
        label_parts = [f"BB{nid}"]
        if block.label:
            label_parts.append(f"[{block.label}]")
        instrs = []
        for instr in block.instructions:
            from cfg_builder import node_to_str
            s = node_to_str(instr).replace('"', '\\"').replace('\n', '\\n')
            instrs.append(s)
        if instrs:
            label_parts.append("\\n".join(instrs))
        label = "\\n".join(label_parts)

        # Color special blocks
        color = "lightyellow"
        if block.label == "ENTRY":
            color = "lightgreen"
        elif block.label == "EXIT":
            color = "lightsalmon"
        elif block.label and "COND" in block.label:
            color = "lightblue"

        lines.append(f'  {nid} [label="{label}", fillcolor={color}];')

    for src, dst, data in graph.edges(data=True):
        elabel = data.get('label', '')
        lines.append(f'  {src} -> {dst} [label="{elabel}"];')

    lines.append("}")
    text = '\n'.join(lines)
    with open(filename, 'w', encoding='utf-8') as f:
        f.write(text)
    return filename


def export_dot_string(graph, title="CFG"):
    """
    Build the same Graphviz DOT representation as export_dot, but return it as a string.
    Used by process_code() and the Streamlit dashboard without writing temp files.
    """
    lines = [f'digraph "{title}" {{']
    lines.append('  graph [fontname="Helvetica", rankdir=TB];')
    lines.append('  node [shape=box, fontname="Courier", fontsize=10, style=filled, fillcolor=lightyellow];')
    lines.append('  edge [fontname="Helvetica", fontsize=9];')

    for nid, data in graph.nodes(data=True):
        block = data['block']
        label_parts = [f"BB{nid}"]
        if block.label:
            label_parts.append(f"[{block.label}]")
        instrs = []
        for instr in block.instructions:
            from cfg_builder import node_to_str
            s = node_to_str(instr).replace('"', '\\"').replace('\n', '\\n')
            instrs.append(s)
        if instrs:
            label_parts.append("\\n".join(instrs))
        label = "\\n".join(label_parts)

        color = "lightyellow"
        if block.label == "ENTRY":
            color = "lightgreen"
        elif block.label == "EXIT":
            color = "lightsalmon"
        elif block.label and "COND" in block.label:
            color = "lightblue"

        lines.append(f'  {nid} [label="{label}", fillcolor={color}];')

    for src, dst, edata in graph.edges(data=True):
        elabel = edata.get('label', '')
        lines.append(f'  {src} -> {dst} [label="{elabel}"];')

    lines.append("}")
    return '\n'.join(lines)


def render_dot(dot_file, output_file=None, fmt="png"):
    """Render a DOT file using Graphviz."""
    if output_file is None:
        output_file = dot_file.replace(".dot", f".{fmt}")
    ret = os.system(f"dot -T{fmt} {dot_file} -o {output_file}")
    if ret == 0:
        return output_file
    return None
