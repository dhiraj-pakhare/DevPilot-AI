import hashlib
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tree_sitter import Language, Node, Parser

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ParsedChunk:
    """Syntax-aware code chunk extracted from a single source file."""

    file_path: str
    language: str
    symbol_name: str
    symbol_type: str
    start_line: int
    end_line: int
    source_code: str
    parent_symbol: str | None = None
    signature: str | None = None
    docstring: str | None = None
    content_hash: str = ""


@dataclass
class ParsedFileResult:
    """Structured parse outcome for a single source file."""

    file_path: str
    language: str
    sha256: str
    size_bytes: int
    imports: list[str] = field(default_factory=list)
    chunks: list[ParsedChunk] = field(default_factory=list)
    parse_error: str | None = None


# Extension -> normalized language name used by Phase 3 parser.
PARSE_EXTENSION_MAP: dict[str, str] = {
    ".py": "Python",
    ".pyi": "Python",
    ".js": "JavaScript",
    ".mjs": "JavaScript",
    ".cjs": "JavaScript",
    ".jsx": "JavaScript",
    ".ts": "TypeScript",
    ".mts": "TypeScript",
    ".cts": "TypeScript",
    ".tsx": "TypeScript",
    ".java": "Java",
    ".c": "C",
    ".h": "C",
    ".cpp": "C++",
    ".cc": "C++",
    ".cxx": "C++",
    ".hpp": "C++",
    ".go": "Go",
    ".sql": "SQL",
}

SUPPORTED_LANGUAGES: frozenset[str] = frozenset(PARSE_EXTENSION_MAP.values())


def _load_tree_sitter_languages() -> dict[str, Language]:
    """Load available tree-sitter language grammars lazily and safely."""
    loaded: dict[str, Language] = {}

    loaders: list[tuple[str, str, str]] = [
        ("Python", "tree_sitter_python", "language"),
        ("JavaScript", "tree_sitter_javascript", "language"),
        ("TypeScript", "tree_sitter_typescript", "language_typescript"),
        ("TSX", "tree_sitter_typescript", "language_tsx"),
        ("Java", "tree_sitter_java", "language"),
        ("C", "tree_sitter_c", "language"),
        ("C++", "tree_sitter_cpp", "language"),
        ("Go", "tree_sitter_go", "language"),
    ]
    for name, module_name, func_name in loaders:
        try:
            mod = __import__(module_name)
            loaded[name] = Language(getattr(mod, func_name)())
        except Exception as exc:  # pragma: no cover - depends on installed wheels
            logger.warning("Tree-sitter grammar '%s' unavailable: %s", name, exc)

    return loaded


_LANGUAGES: dict[str, Language] | None = None


def get_ts_language(language: str, file_path: str = "") -> Language | None:
    global _LANGUAGES
    if _LANGUAGES is None:
        _LANGUAGES = _load_tree_sitter_languages()
    if language == "TypeScript" and file_path.lower().endswith(".tsx"):
        return _LANGUAGES.get("TSX") or _LANGUAGES.get("TypeScript")
    return _LANGUAGES.get(language)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def _node_text(node: Node, source_bytes: bytes) -> str:
    return source_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _extract_signature(node: Node, source_bytes: bytes) -> str | None:
    text = _node_text(node, source_bytes)
    first_line = text.splitlines()[0].strip() if text else ""
    if not first_line:
        return None
    return first_line[:240]


def _extract_leading_comment(node: Node, source_bytes: bytes) -> str | None:
    prev = node.prev_sibling
    comments: list[str] = []
    while prev is not None and prev.type == "comment":
        comments.append(_node_text(prev, source_bytes).strip())
        prev = prev.prev_sibling
    if not comments:
        return None
    comments.reverse()
    return "\n".join(comments)[:500]


def _extract_python_docstring(node: Node, source_bytes: bytes) -> str | None:
    body = node.child_by_field_name("body")
    if body is None or not body.children:
        return None
    first = body.children[0]
    if first.type == "expression_statement" and first.children:
        expr = first.children[0]
        if expr.type == "string":
            raw = _node_text(expr, source_bytes).strip()
            return raw.strip("\"'")[:500]
    return None


def _find_child_name(node: Node, source_bytes: bytes) -> str | None:
    name_node = node.child_by_field_name("name")
    if name_node is not None:
        return _node_text(name_node, source_bytes).strip()

    declarator = node.child_by_field_name("declarator")
    if declarator is not None:
        nested = _find_child_name(declarator, source_bytes)
        if nested:
            return nested
        if declarator.type in {"identifier", "field_identifier", "type_identifier"}:
            return _node_text(declarator, source_bytes).strip()

    for child in node.children:
        if child.type in {"identifier", "type_identifier", "property_identifier", "field_identifier"}:
            return _node_text(child, source_bytes).strip()
    return None


def _split_oversized_chunk(
    chunk: ParsedChunk,
    max_chunk_lines: int,
    overlap_lines: int,
) -> list[ParsedChunk]:
    lines = chunk.source_code.splitlines()
    if len(lines) <= max_chunk_lines:
        return [chunk]

    parts: list[ParsedChunk] = []
    step = max(1, max_chunk_lines - overlap_lines)
    idx = 0
    part_num = 1
    while idx < len(lines):
        end_idx = min(len(lines), idx + max_chunk_lines)
        sub_source = "\n".join(lines[idx:end_idx])
        sub_start = chunk.start_line + idx
        sub_end = chunk.start_line + end_idx - 1
        parts.append(
            ParsedChunk(
                file_path=chunk.file_path,
                language=chunk.language,
                symbol_name=f"{chunk.symbol_name}#part{part_num}",
                symbol_type=chunk.symbol_type,
                parent_symbol=chunk.parent_symbol,
                signature=chunk.signature if part_num == 1 else None,
                docstring=chunk.docstring if part_num == 1 else None,
                start_line=sub_start,
                end_line=sub_end,
                source_code=sub_source,
                content_hash=_sha256_text(
                    f"{chunk.file_path}:{sub_start}:{sub_end}:{sub_source}"
                ),
            )
        )
        if end_idx >= len(lines):
            break
        idx += step
        part_num += 1
    return parts


def _dedupe_chunks(chunks: list[ParsedChunk]) -> list[ParsedChunk]:
    seen: set[tuple[str, int, int, str]] = set()
    unique: list[ParsedChunk] = []
    for chunk in chunks:
        key = (chunk.file_path, chunk.start_line, chunk.end_line, chunk.content_hash)
        if key in seen:
            continue
        seen.add(key)
        unique.append(chunk)
    return unique


def _fallback_line_chunks(
    file_path: str,
    language: str,
    source_text: str,
    max_chunk_lines: int,
    overlap_lines: int,
) -> list[ParsedChunk]:
    lines = source_text.splitlines()
    if not lines:
        return []
    base = ParsedChunk(
        file_path=file_path,
        language=language,
        symbol_name=Path(file_path).name,
        symbol_type="file",
        start_line=1,
        end_line=len(lines),
        source_code=source_text,
        content_hash=_sha256_text(f"{file_path}:1:{len(lines)}:{source_text}"),
    )
    return _split_oversized_chunk(base, max_chunk_lines, overlap_lines)


def _extract_python_ast(
    root: Node,
    file_path: str,
    source_bytes: bytes,
) -> tuple[list[str], list[ParsedChunk]]:
    imports: list[str] = []
    chunks: list[ParsedChunk] = []

    def _visit(node: Node, parent_class: str | None = None) -> None:
        for child in node.children:
            if child.type in {"import_statement", "import_from_statement"}:
                imports.append(_node_text(child, source_bytes).strip())
            elif child.type == "decorated_definition":
                inner = child.child_by_field_name("definition")
                if inner is not None and inner.type in {"function_definition", "class_definition"}:
                    _handle_def(child, inner, parent_class)
            elif child.type in {"function_definition", "class_definition"}:
                _handle_def(child, child, parent_class)

    def _handle_def(span_node: Node, def_node: Node, parent_class: str | None) -> None:
        name = _find_child_name(def_node, source_bytes) or "<anonymous>"
        is_class = def_node.type == "class_definition"
        symbol_type = "class" if is_class else ("method" if parent_class else "function")
        source_code = _node_text(span_node, source_bytes)
        start_line = span_node.start_point[0] + 1
        end_line = span_node.end_point[0] + 1

        chunks.append(
            ParsedChunk(
                file_path=file_path,
                language="Python",
                symbol_name=name,
                symbol_type=symbol_type,
                parent_symbol=parent_class,
                signature=_extract_signature(def_node, source_bytes),
                docstring=_extract_python_docstring(def_node, source_bytes),
                start_line=start_line,
                end_line=end_line,
                source_code=source_code,
                content_hash=_sha256_text(f"{file_path}:{start_line}:{end_line}:{source_code}"),
            )
        )

        if is_class:
            body = def_node.child_by_field_name("body")
            if body is not None:
                _visit(body, parent_class=name)

    _visit(root, None)
    return imports, chunks


def _extract_generic_ast(
    root: Node,
    file_path: str,
    language: str,
    source_bytes: bytes,
) -> tuple[list[str], list[ParsedChunk]]:
    """Extract functions, methods, classes, interfaces, structs, and imports for JS/TS/Java/C/C++/Go."""
    imports: list[str] = []
    chunks: list[ParsedChunk] = []

    import_types = {"import_statement", "import_declaration", "preproc_include"}
    class_types = {
        "class_declaration",
        "class_specifier",
        "interface_declaration",
        "struct_specifier",
        "type_declaration",
    }
    func_types = {
        "function_declaration",
        "function_definition",
        "method_declaration",
        "method_definition",
        "constructor_declaration",
    }

    def _visit(node: Node, parent_class: str | None = None) -> None:
        for child in node.children:
            ctype = child.type
            if ctype in import_types:
                imports.append(_node_text(child, source_bytes).strip()[:300])
                continue

            if ctype == "export_statement":
                _visit(child, parent_class)
                continue

            if ctype == "lexical_declaration":
                # Capture JS/TS arrow functions assigned to const/let variables.
                for decl in child.children:
                    if decl.type == "variable_declarator":
                        val = decl.child_by_field_name("value")
                        if val is not None and val.type in {"arrow_function", "function_expression"}:
                            name = _find_child_name(decl, source_bytes) or "<anonymous>"
                            src = _node_text(child, source_bytes)
                            s_line = child.start_point[0] + 1
                            e_line = child.end_point[0] + 1
                            chunks.append(
                                ParsedChunk(
                                    file_path=file_path,
                                    language=language,
                                    symbol_name=name,
                                    symbol_type="function",
                                    parent_symbol=parent_class,
                                    signature=_extract_signature(child, source_bytes),
                                    docstring=_extract_leading_comment(child, source_bytes),
                                    start_line=s_line,
                                    end_line=e_line,
                                    source_code=src,
                                    content_hash=_sha256_text(f"{file_path}:{s_line}:{e_line}:{src}"),
                                )
                            )
                continue

            if ctype in class_types:
                name = _find_child_name(child, source_bytes) or "<anonymous>"
                symbol_type = "interface" if "interface" in ctype else ("struct" if "struct" in ctype else "class")
                src = _node_text(child, source_bytes)
                s_line = child.start_point[0] + 1
                e_line = child.end_point[0] + 1
                chunks.append(
                    ParsedChunk(
                        file_path=file_path,
                        language=language,
                        symbol_name=name,
                        symbol_type=symbol_type,
                        parent_symbol=parent_class,
                        signature=_extract_signature(child, source_bytes),
                        docstring=_extract_leading_comment(child, source_bytes),
                        start_line=s_line,
                        end_line=e_line,
                        source_code=src,
                        content_hash=_sha256_text(f"{file_path}:{s_line}:{e_line}:{src}"),
                    )
                )
                body = child.child_by_field_name("body")
                if body is not None:
                    _visit(body, parent_class=name)
                continue

            if ctype in func_types:
                name = _find_child_name(child, source_bytes) or "<anonymous>"
                symbol_type = "method" if (parent_class or "method" in ctype) else "function"
                src = _node_text(child, source_bytes)
                s_line = child.start_point[0] + 1
                e_line = child.end_point[0] + 1
                chunks.append(
                    ParsedChunk(
                        file_path=file_path,
                        language=language,
                        symbol_name=name,
                        symbol_type=symbol_type,
                        parent_symbol=parent_class,
                        signature=_extract_signature(child, source_bytes),
                        docstring=_extract_leading_comment(child, source_bytes),
                        start_line=s_line,
                        end_line=e_line,
                        source_code=src,
                        content_hash=_sha256_text(f"{file_path}:{s_line}:{e_line}:{src}"),
                    )
                )
                continue

            if ctype in {"namespace_definition", "declaration_list", "class_body", "program", "translation_unit"}:
                _visit(child, parent_class)

    _visit(root, None)
    return imports, chunks


_SQL_DEF_RE = re.compile(
    r"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?(?:TEMP(?:ORARY)?\s+)?"
    r"(TABLE|VIEW|INDEX|FUNCTION|PROCEDURE|TRIGGER)\s+(?:IF\s+NOT\s+EXISTS\s+)?([A-Za-z0-9_.\"`]+)",
    re.IGNORECASE,
)


def _extract_sql_statements(
    file_path: str,
    source_text: str,
    max_chunk_lines: int,
    overlap_lines: int,
) -> list[ParsedChunk]:
    """Lightweight statement-boundary parser for SQL files (CREATE TABLE/VIEW/FUNCTION/etc.)."""
    chunks: list[ParsedChunk] = []
    lines = source_text.splitlines()
    buf: list[str] = []
    start_line = 1

    def _flush(end_line: int) -> None:
        nonlocal buf
        stmt = "\n".join(buf).strip()
        if not stmt:
            buf = []
            return
        match = _SQL_DEF_RE.match(stmt)
        if match:
            symbol_type = match.group(1).lower()
            symbol_name = match.group(2).strip("\"`")
        else:
            symbol_type = "statement"
            symbol_name = stmt.split()[0].upper() if stmt.split() else "sql"
        raw = "\n".join(buf)
        chunks.append(
            ParsedChunk(
                file_path=file_path,
                language="SQL",
                symbol_name=symbol_name,
                symbol_type=symbol_type,
                signature=stmt.splitlines()[0][:240],
                start_line=start_line,
                end_line=end_line,
                source_code=raw,
                content_hash=_sha256_text(f"{file_path}:{start_line}:{end_line}:{raw}"),
            )
        )
        buf = []

    for line_no, line in enumerate(lines, start=1):
        if not buf and line.strip():
            start_line = line_no
        buf.append(line)
        if ";" in line:
            _flush(line_no)

    if buf:
        _flush(len(lines))

    expanded: list[ParsedChunk] = []
    for c in chunks:
        expanded.extend(_split_oversized_chunk(c, max_chunk_lines, overlap_lines))
    return _dedupe_chunks(expanded)


def parse_source_file(
    abs_path: Path,
    rel_path: str,
    language: str,
    max_chunk_lines: int = 120,
    overlap_lines: int = 10,
) -> ParsedFileResult:
    """Parse a single source file into syntax-aware chunks without crashing on malformed input."""
    try:
        source_bytes = abs_path.read_bytes()
    except OSError as exc:
        return ParsedFileResult(
            file_path=rel_path,
            language=language,
            sha256="",
            size_bytes=0,
            parse_error=f"Failed to read file: {exc}",
        )

    sha256 = hashlib.sha256(source_bytes).hexdigest()
    source_text = source_bytes.decode("utf-8", errors="replace")

    if language == "SQL":
        chunks = _extract_sql_statements(rel_path, source_text, max_chunk_lines, overlap_lines)
        if not chunks and source_text.strip():
            chunks = _fallback_line_chunks(rel_path, language, source_text, max_chunk_lines, overlap_lines)
        return ParsedFileResult(
            file_path=rel_path,
            language=language,
            sha256=sha256,
            size_bytes=len(source_bytes),
            chunks=chunks,
        )

    ts_lang = get_ts_language(language, rel_path)
    if ts_lang is None:
        return ParsedFileResult(
            file_path=rel_path,
            language=language,
            sha256=sha256,
            size_bytes=len(source_bytes),
            chunks=_fallback_line_chunks(rel_path, language, source_text, max_chunk_lines, overlap_lines),
            parse_error=f"Tree-sitter grammar unavailable for {language}; used line-window fallback.",
        )

    parse_error: str | None = None
    try:
        parser = Parser(ts_lang)
        tree = parser.parse(source_bytes)
        if tree.root_node.has_error:
            parse_error = "Syntax errors detected during Tree-sitter parsing; partial AST extracted."

        if language == "Python":
            imports, chunks = _extract_python_ast(tree.root_node, rel_path, source_bytes)
        else:
            imports, chunks = _extract_generic_ast(tree.root_node, rel_path, language, source_bytes)
    except Exception as exc:
        logger.warning("Tree-sitter parse failed for %s: %s", rel_path, exc)
        return ParsedFileResult(
            file_path=rel_path,
            language=language,
            sha256=sha256,
            size_bytes=len(source_bytes),
            chunks=_fallback_line_chunks(rel_path, language, source_text, max_chunk_lines, overlap_lines),
            parse_error=f"Parse exception: {exc}",
        )

    if not chunks and source_text.strip():
        chunks = _fallback_line_chunks(rel_path, language, source_text, max_chunk_lines, overlap_lines)

    expanded: list[ParsedChunk] = []
    for chunk in chunks:
        expanded.extend(_split_oversized_chunk(chunk, max_chunk_lines, overlap_lines))

    return ParsedFileResult(
        file_path=rel_path,
        language=language,
        sha256=sha256,
        size_bytes=len(source_bytes),
        imports=imports[:100],
        chunks=_dedupe_chunks(expanded),
        parse_error=parse_error,
    )
