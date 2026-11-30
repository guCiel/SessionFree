"""sessionfree command line interface.

Usage::

    sfree list                          # sessions per agent
    sfree list <agent> [--days N]
    sfree show <agent> <session-id> [--json|--md]
    sfree convert <src> <session-id> --to <dst> [--out DIR] ...
    sfree convert <src> --file <path> --to <dst> [--out DIR]
    sfree import <dst> <artifact-dir> [--dry-run]
    sfree migrate <src> <session-id> --to <dst> [--dry-run]
    sfree migrate <src> --file <path> --to <dst>

``--file <path>`` reads the source session from an explicit file instead of
the agent's default storage location. ``--to json`` exports any session as a
plain, human-readable JSON document (``sessionfree.json.v1``); use
``--out DIR`` to choose the output directory.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import AGENTS, __version__
from .model import Session
from .readers import get_reader
from .writers import WRITERS, get_writer


def _now() -> float:
    return time.time()


def _make_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="sfree",
        description="Cross-agent session history sharing: read one agent's "
                    "sessions and convert them into another agent's format.",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("list", help="list sessions of all or one agent")
    sp.add_argument("agent", nargs="?", choices=sorted(AGENTS))
    sp.add_argument("--days", type=int, default=None, help="only sessions updated within N days")

    sp = sub.add_parser("show", help="dump one session (json or markdown)")
    sp.add_argument("agent", choices=sorted(AGENTS))
    sp.add_argument("session_id")
    sp.add_argument("--json", action="store_true", dest="as_json")
    sp.add_argument("--md", action="store_true", dest="as_md")

    sp = sub.add_parser("convert", help="convert a session into a target agent's format")
    sp.add_argument("src", choices=sorted(AGENTS))
    sp.add_argument("session_id", nargs="?", default=None)
    sp.add_argument("--file", type=Path, default=None,
                    help="source session file path; when omitted, sessions are looked up in the default location by id")
    sp.add_argument("--all", action="store_true", help="convert every session (optionally filtered)")
    sp.add_argument("--filter-cwd", default=None, help="batch: only sessions whose cwd starts with this path")
    sp.add_argument("--days", type=int, default=None, help="batch: only sessions updated within N days")
    sp.add_argument("--max", type=int, default=None, dest="max_n", help="batch: at most N sessions")
    sp.add_argument("--to", dest="dst", choices=sorted(WRITERS), required=True)
    sp.add_argument("--out", type=Path, default=None, help="artifact output dir (default: temp)")
    sp.add_argument("--as-id", default=None, help="override the new session id")
    sp.add_argument("--cwd", default=None, help="override the session cwd")
    sp.add_argument("--title", default=None, help="override the session title")
    sp.add_argument("--model", default=None, help="override the model name")
    sp.add_argument("--agent", default=None, help="openclaw target agent id (default: main)")
    sp.add_argument("--include-plugin-messages", action="store_true",
                    help="dsh: keep injected runtime-context user messages")

    sp = sub.add_parser("import", help="install a converted artifact into the target agent's storage")
    sp.add_argument("dst", choices=sorted(WRITERS))
    sp.add_argument("artifact_dir", type=Path)
    sp.add_argument("--dry-run", action="store_true")
    sp.add_argument("--agent", default=None, help="openclaw target agent id (default: main)")
    sp.add_argument("--out", type=Path, default=None, help="json export: target directory (default: cwd)")

    sp = sub.add_parser("migrate", help="convert + import in one step")
    sp.add_argument("src", choices=sorted(AGENTS))
    sp.add_argument("session_id", nargs="?", default=None)
    sp.add_argument("--file", type=Path, default=None,
                    help="source session file path; when omitted, sessions are looked up in the default location by id")
    sp.add_argument("--all", action="store_true", help="migrate every session (optionally filtered)")
    sp.add_argument("--filter-cwd", default=None, help="batch: only sessions whose cwd starts with this path")
    sp.add_argument("--days", type=int, default=None, help="batch: only sessions updated within N days")
    sp.add_argument("--max", type=int, default=None, dest="max_n", help="batch: at most N sessions")
    sp.add_argument("--to", dest="dst", choices=sorted(WRITERS), required=True)
    sp.add_argument("--dry-run", action="store_true")
    sp.add_argument("--as-id", default=None)
    sp.add_argument("--cwd", default=None)
    sp.add_argument("--title", default=None)
    sp.add_argument("--model", default=None)
    sp.add_argument("--agent", default=None, help="openclaw target agent id (default: main)")
    sp.add_argument("--out", type=Path, default=None, help="json export: target directory (default: cwd)")
    sp.add_argument("--keep-artifacts", action="store_true", help="keep the temp artifact dir on success")

    sp = sub.add_parser("distill", help="extract reusable knowledge from sessions into a distill store")
    sp.add_argument("agent", nargs="?", choices=sorted(AGENTS))
    sp.add_argument("session_id", nargs="?", default=None)
    sp.add_argument("--all", action="store_true", help="distill every session (optionally filtered)")
    sp.add_argument("--store", type=Path, default=None, help="distill store path (default: ~/.sessionfree/<agent>.distill.json)")
    sp.add_argument("--rebuild", action="store_true", help="ignore the saved cursor and reprocess from scratch (idempotent)")
    sp.add_argument("--min-score", type=float, default=0.0, help="drop items below this reuse score")
    sp.add_argument("--no-reduce", action="store_true", help="skip the program-side pre-filter (keep all raw candidates)")
    sp.add_argument("--llm", nargs="?", const="", default=None,
                    help="use the LLM scorer; optionally name a provider (default: config 'active')")
    sp.add_argument("--concurrency", type=int, default=None, help="LLM: number of batches to run in parallel (default 6)")
    sp.add_argument("--config", type=Path, default=None, help="distill LLM config path (default: ~/.sessionfree/distill.config.json)")
    sp.add_argument("--init-config", action="store_true", help="write a config template with provider presets and exit")
    sp.add_argument("--force", action="store_true", help="with --init-config: overwrite an existing config")
    sp.add_argument("--filter-cwd", default=None, help="batch: only sessions whose cwd starts with this path")
    sp.add_argument("--days", type=int, default=None, help="batch: only sessions updated within N days")
    sp.add_argument("--max", type=int, default=None, dest="max_n", help="batch: at most N sessions")
    sp.add_argument("--active-only", action="store_true", help="print only active items")

    sp = sub.add_parser("render", help="render a distill store's active items into an agent-neutral knowledge block")
    sp.add_argument("agent", nargs="?", choices=sorted(AGENTS))
    sp.add_argument("--store", type=Path, default=None, help="distill store path (default: ~/.sessionfree/<agent>.distill.json)")
    sp.add_argument("--min-score", type=float, default=0.0, help="only items at or above this score")
    sp.add_argument("--type", action="append", dest="types", default=None,
                    choices=sorted(("bugfix", "command", "pitfall", "decision", "preference")),
                    help="restrict to these item types (repeatable)")
    sp.add_argument("--out", type=Path, default=None, help="write to this file instead of stdout")

    sp = sub.add_parser("land", help="write a distill store's active items into an agent's memory (hermes)")
    sp.add_argument("agent", choices=["hermes"], help="target agent (only hermes supported for now)")
    sp.add_argument("--store", type=Path, default=None, help="distill store path (default: ~/.sessionfree/<agent>.distill.json)")
    sp.add_argument("--min-score", type=float, default=0.7, help="only land items at or above this score")
    sp.add_argument("--write", action="store_true", help="actually write (default: preview only)")
    sp.add_argument("--no-backup", action="store_true", help="with --write: skip backing up the memory files")
    return p


def _days_cutoff(days: Optional[int]) -> Optional[float]:
    if days is None:
        return None
    return _now() - days * 86400


def _batch_infos(infos: List, args: argparse.Namespace) -> List:
    """Apply --filter-cwd / --days / --max to a session list."""
    if args.filter_cwd:
        fc = str(args.filter_cwd).rstrip("/")
        infos = [i for i in infos if (i.cwd or "").startswith(fc)]
    cutoff = _days_cutoff(args.days)
    if cutoff is not None:
        infos = [i for i in infos if (i.updated or 0) >= cutoff]
    if getattr(args, "max_n", None):
        infos = infos[: args.max_n]
    return infos


def cmd_list(args: argparse.Namespace) -> int:
    from .readers import READERS

    agents = [args.agent] if args.agent else sorted(READERS)
    cutoff = _days_cutoff(args.days)
    total = 0
    for agent in agents:
        try:
            infos = get_reader(agent).discover()
        except Exception as exc:  # noqa: BLE001
            print(f"{agent}: error: {exc}")
            continue
        if cutoff is not None:
            infos = [i for i in infos if (i.updated or 0) >= cutoff]
        total += len(infos)
        print(f"== {agent} ({len(infos)} sessions)")
        for i in sorted(infos, key=lambda x: x.updated or 0, reverse=True)[:20]:
            ts = time.strftime("%Y-%m-%d %H:%M", time.localtime(i.updated or 0))
            title = (i.title or "").replace("\n", " ")[:48]
            print(f"  {ts}  {i.id}  {title}  ({i.cwd or '?'})")
    print(f"\n{total} sessions total")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    session = get_reader(args.agent).read(args.session_id)
    if args.as_json:
        print(json.dumps(session.to_dict(), ensure_ascii=False, indent=2))
        return 0
    if args.as_md:
        print(_to_markdown(session))
        return 0
    print(
        f"# {session.title or '(untitled)'}\n"
        f"- id: {session.id}\n"
        f"- cwd: {session.cwd or '-'}\n"
        f"- model: {session.model or '-'}\n"
        f"- source: {session.source}:{session.source_file}\n"
        f"- created: {time.strftime('%Y-%m-%d %H:%M', time.localtime(session.created_at)) if session.created_at else '-'}\n"
        f"- messages: {len(session.messages)}"
    )
    for m in session.messages:
        role = m.role
        text = m.text().replace("\n", " ")[:120]
        print(f"\n[{role}] {text}")
    return 0


def _to_markdown(s: Session) -> str:
    lines = [f"# {s.title or '(untitled)'}", ""]
    lines.append(f"- agent: {s.source}")
    lines.append(f"- cwd: {s.cwd or '-'}")
    lines.append(f"- model: {s.model or '-'}")
    lines.append("")
    for m in s.messages:
        lines.append(f"**{m.role}**")
        lines.append("")
        lines.append(m.text())
        lines.append("")
    return "\n".join(lines)


def _convert(session: Session, dst: str, args: argparse.Namespace, out_dir: Path) -> Dict[str, Any]:
    writer = get_writer(dst)
    opts: Dict[str, Any] = {
        "as_id": args.as_id,
        "cwd": args.cwd,
        "title": args.title,
        "model": args.model,
        "agent": args.agent,
    }
    if getattr(args, "include_plugin_messages", False):
        opts["include_plugin_messages"] = True
    files = writer.render(session, opts)
    for f in files:
        target = out_dir / f.rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(f.data)
    return {"writer": writer, "out_dir": out_dir, "files": [f.rel_path for f in files]}


def cmd_convert(args: argparse.Namespace) -> int:
    reader = get_reader(args.src)
    if args.all:
        if args.file:
            print("error: --file and --all are mutually exclusive", file=sys.stderr)
            return 1
        return _convert_batch(reader, args, install=False)
    if args.file:
        session = reader.read_path(args.file, args.session_id)
    elif args.session_id:
        session = reader.read(args.session_id)
    else:
        print("error: pass a <session-id>, --file <path> or --all", file=sys.stderr)
        return 1
    session.source = args.src
    if args.out:
        out_dir = args.out
        out_dir.mkdir(parents=True, exist_ok=True)
        ctx = _convert(session, args.dst, args, out_dir)
    else:
        with tempfile.TemporaryDirectory(prefix="sfree-") as tmp:
            ctx = _convert(session, args.dst, args, Path(tmp))
            for rel in ctx["files"]:
                print(rel)
            print("(artifacts written to a temp dir; use --out DIR to keep, "
                  "or `sfree import` / `sfree migrate` to install)")
            return 0
    for rel in ctx["files"]:
        print(out_dir / rel)
    return 0


def _convert_batch(reader: Any, args: argparse.Namespace, install: bool) -> int:
    infos = _batch_infos(reader.discover(), args)
    if not infos:
        print("no sessions match the filters")
        return 0
    if args.as_id:
        print(f"note: ignoring --as-id for batch conversion ({len(infos)} sessions)", file=sys.stderr)
        args.as_id = None
    if install:
        return _migrate_batch(reader, infos, args)
    if not args.out:
        print("error: batch convert needs --out DIR", file=sys.stderr)
        return 1
    out_dir = args.out
    out_dir.mkdir(parents=True, exist_ok=True)
    errors = []
    for i, info in enumerate(infos, 1):
        print(f"[{i}/{len(infos)}] {info.id} ({info.cwd or '?'})")
        try:
            session = reader.read(info.id)
            session.source = args.src
            _convert(session, args.dst, args, out_dir)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{info.id}: {exc}")
    for rel in sorted(str(p.relative_to(out_dir)) for p in out_dir.rglob("*") if p.is_file()):
        print(out_dir / rel)
    if errors:
        print("errors:", file=sys.stderr)
        for e in errors:
            print("  ", e, file=sys.stderr)
        return 1
    return 0


def _migrate_batch(reader: Any, infos: List, args: argparse.Namespace) -> int:
    writer = get_writer(args.dst)
    with tempfile.TemporaryDirectory(prefix="sfree-") as tmp:
        tmp_path = Path(tmp)
        errors = []
        for i, info in enumerate(infos, 1):
            print(f"[{i}/{len(infos)}] {info.id} ({info.cwd or '?'})")
            try:
                session = reader.read(info.id)
                session.source = args.src
                _convert(session, args.dst, args, tmp_path)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{info.id}: {exc}")
        opts: Dict[str, Any] = {"dry_run": args.dry_run, "agent": args.agent}
        if getattr(args, "out", None) is not None:
            opts["out_dir"] = args.out
        result = writer.install(tmp_path, opts)
        d = result.as_dict()
        if errors:
            d["errors"] = errors + d.get("errors", [])
        if not args.dry_run and args.keep_artifacts and result.ok:
            keep = Path.home() / ".sessionfree" / "artifacts"
            keep.mkdir(parents=True, exist_ok=True)
            for f in tmp_path.rglob("*"):
                if f.is_file():
                    rel = f.relative_to(tmp_path)
                    dst = keep / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.write_bytes(f.read_bytes())
            d["artifacts"] = [str(keep / f.relative_to(tmp_path)) for f in tmp_path.rglob("*") if f.is_file()]
        _print_result(d)
        return 0 if result.ok and not errors else 1


def cmd_import(args: argparse.Namespace) -> int:
    writer = get_writer(args.dst)
    opts: Dict[str, Any] = {"dry_run": args.dry_run, "agent": args.agent}
    if args.out is not None:
        opts["out_dir"] = args.out
    result = writer.install(args.artifact_dir, opts)
    _print_result(result.as_dict())
    return 0 if result.ok else 1


def cmd_migrate(args: argparse.Namespace) -> int:
    reader = get_reader(args.src)
    if args.all:
        if args.file:
            print("error: --file and --all are mutually exclusive", file=sys.stderr)
            return 1
        return _convert_batch(reader, args, install=True)
    if args.file:
        session = reader.read_path(args.file, args.session_id)
    elif args.session_id:
        session = reader.read(args.session_id)
    else:
        print("error: pass a <session-id>, --file <path> or --all", file=sys.stderr)
        return 1
    session.source = args.src
    with tempfile.TemporaryDirectory(prefix="sfree-") as tmp:
        tmp_path = Path(tmp)
        ctx = _convert(session, args.dst, args, tmp_path)
        writer = ctx["writer"]
        opts: Dict[str, Any] = {"dry_run": args.dry_run, "agent": args.agent}
        if args.out is not None:
            opts["out_dir"] = args.out
        result = writer.install(tmp_path, opts)
        d = result.as_dict()
        if not args.dry_run and args.keep_artifacts and result.ok:
            keep = Path.home() / ".sessionfree" / "artifacts"
            keep.mkdir(parents=True, exist_ok=True)
            for f in ctx["files"]:
                src = tmp_path / f
                dst = keep / f
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(src.read_bytes())
            d["artifacts"] = [str(keep / f) for f in ctx["files"]]
        _print_result(d)
        return 0 if result.ok else 1


def cmd_distill(args: argparse.Namespace) -> int:
    from .distill import config as distill_config
    from .distill import distill_all, distill_session, LLMScorer
    from .distill.pipeline import default_store_path
    from .distill.schema import DistillStore

    if args.init_config:
        path = distill_config.write_template(args.config, force=args.force)
        print(f"wrote distill config template: {path}")
        print("edit it to pick a provider ('active') and fill in api_key/model, "
              "then run with --llm")
        return 0

    if not args.agent:
        print("error: agent is required (unless using --init-config)", file=sys.stderr)
        return 1

    store_path = args.store or default_store_path(args.agent)

    scorer = None
    if args.llm is not None:
        cfg = distill_config.load(args.config)
        provider = distill_config.resolve_provider(cfg, args.llm or None)
        if args.concurrency:
            provider["concurrency"] = args.concurrency
        scorer = LLMScorer(provider, min_score=args.min_score)
        print(f"using LLM scorer: provider={provider['_name']} kind={provider['kind']} "
              f"model={provider.get('model', '-')} batch={provider.get('batch_size')} "
              f"concurrency={provider.get('concurrency', 6)}")

    if args.all:
        def _progress(n, total, sid, ncands):
            if ncands < 0:
                print(f"  [collect {n}/{total}] {sid[:24]} error", file=sys.stderr)
            elif n % 25 == 0 or n == total:
                print(f"  [collect {n}/{total}] pooled candidates...", flush=True)

        def _score_progress(done, total_batches):
            if done % 5 == 0 or done == total_batches:
                print(f"  [score {done}/{total_batches} batches]", flush=True)

        agg = distill_all(
            args.agent, store_path, scorer=scorer, rebuild=args.rebuild, min_score=args.min_score,
            filter_cwd=args.filter_cwd, days=args.days, max_n=args.max_n,
            progress=_progress, score_progress=_score_progress, reduce_on=not args.no_reduce,
        )
        print(f"distilled {agg['sessions']}/{agg.get('total', agg['sessions'])} session(s): "
              f"{agg['candidates']} candidates → {agg['scored']} scored -> {agg['store']}")
        print(f"  added {agg['added']}, duplicate {agg['duplicate']}, superseded {agg['superseded']}")
        for e in agg["errors"]:
            print(f"  error: {e}", file=sys.stderr)
    elif args.session_id:
        r = distill_session(
            args.agent, args.session_id, store_path, scorer=scorer,
            rebuild=args.rebuild, min_score=args.min_score, reduce_on=not args.no_reduce,
        )
        print(f"session {r['session_id']}: {r['candidates']} candidates, {r['scored']} scored "
              f"-> added {r['added']}, duplicate {r['duplicate']}, superseded {r['superseded']}"
              + (f", removed {r['removed']}" if r.get("removed") else ""))
        print(f"  cursor {r['since_id']} -> {r['cursor']}; store {r['store']}")
    else:
        print("error: provide a session id or --all", file=sys.stderr)
        return 1

    store = DistillStore.load(store_path)
    items = store.active_items() if args.active_only else store.items
    print(f"\n== store: {len(items)} item(s)"
          f"{' (active)' if args.active_only else ''}, {len(store.active_items())} active")
    for it in sorted(items, key=lambda x: x.score, reverse=True)[:30]:
        flag = "" if it.status == "active" else f" [{it.status}]"
        print(f"  [{it.type}] {it.score:.2f} {it.title}{flag}")
    return 0


def cmd_land(args: argparse.Namespace) -> int:
    from .distill import land_hermes
    from .distill.pipeline import default_store_path
    from .distill.schema import DistillStore

    store_path = args.store or default_store_path(args.agent)
    store = DistillStore.load(store_path)
    result = land_hermes(
        store, min_score=args.min_score,
        write=args.write, backup=not args.no_backup,
    )

    mode = "WROTE" if result["write"] else "PREVIEW (use --write to apply)"
    print(f"land hermes memory [{mode}]  min-score={args.min_score}")
    for fname in ("USER.md", "MEMORY.md"):
        p = result[fname]
        print(f"\n{fname}  ({p['path']})")
        print(f"  + add {len(p['added'])}, - remove {len(p['removed'])}, "
              f"keep user {p['kept_user']}, total after {p['total_after']}")
    if result["backups"]:
        for b in result["backups"]:
            print(f"  backup: {b}")
    if not result["write"]:
        print("\n注意: 这会写入 hermes 正在使用的记忆文件。写入前建议关闭运行中的 hermes,"
              "避免与其 memory 工具并发写冲突。")
    return 0


def cmd_render(args: argparse.Namespace) -> int:
    from .distill import render_markdown
    from .distill.pipeline import default_store_path
    from .distill.schema import DistillStore

    if args.store:
        store_path = args.store
    elif args.agent:
        store_path = default_store_path(args.agent)
    else:
        print("error: provide an agent or --store", file=sys.stderr)
        return 1

    store = DistillStore.load(store_path)
    md = render_markdown(store, min_score=args.min_score, types=args.types)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(md, encoding="utf-8")
        print(f"wrote {args.out}")
    else:
        print(md)
    return 0


def _print_result(d: Dict[str, Any]) -> None:
    for p in d.get("imported", []):
        print(f"imported: {p}")
    for p in d.get("skipped", []):
        print(f"skipped:  {p}")
    for p in d.get("errors", []):
        print(f"error:    {p}", file=sys.stderr)
    for p in d.get("notes", []):
        print(f"note:     {p}")
    if not d.get("imported") and not d.get("errors"):
        print("nothing was imported")
    if d.get("errors"):
        print("import failed", file=sys.stderr)


def main(argv: Optional[List[str]] = None) -> int:
    args = _make_parser().parse_args(argv)
    try:
        if args.cmd == "list":
            return cmd_list(args)
        if args.cmd == "show":
            return cmd_show(args)
        if args.cmd == "convert":
            return cmd_convert(args)
        if args.cmd == "import":
            return cmd_import(args)
        if args.cmd == "migrate":
            return cmd_migrate(args)
        if args.cmd == "distill":
            return cmd_distill(args)
        if args.cmd == "render":
            return cmd_render(args)
        if args.cmd == "land":
            return cmd_land(args)
    except (FileNotFoundError, KeyError, RuntimeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
