"""CLI-first entrypoint (`bdx`) with universal --json output and embedded MCP server."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Optional

import typer
from rich.console import Console
from rich.table import Table

from .config import find_project_root, init_workspace
from .factory import PanFactory
from .mcp_server import run_mcp_server

app = typer.Typer(
    name="bdx",
    help="bdpan-factory: 本地 Windows 全盘百度网盘 AI 小工厂 (CLI + MCP)",
    no_args_is_help=True,
)
ignore_app = typer.Typer(help="管理不扫描的目录 / Glob 排除规则")
shallow_app = typer.Typer(help="管理浅扫目录（保留顶层目录可见性，不深钻）")
app.add_typer(ignore_app, name="ignore")
app.add_typer(shallow_app, name="shallow")

console = Console()


def _fmt_bytes(n: int) -> str:
    val = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024 or unit == "TB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{n} B"


def _emit_json(data: Any) -> None:
    sys.stdout.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")


@app.command()
def init(
    root: Optional[Path] = typer.Option(None, "--root", help="项目根目录（默认自动定位）"),
    overwrite: bool = typer.Option(False, "--overwrite", help="覆盖已有的 config/policy.yaml"),
    as_json: bool = typer.Option(False, "--json", help="输出结构化 JSON"),
) -> None:
    """初始化本地目录结构与 starter config/policy.yaml。"""
    target = (root or find_project_root()).resolve()
    res = init_workspace(target, overwrite=overwrite)
    if as_json:
        _emit_json(res)
        return
    console.print(f"[green]Initialized bdpan-factory at[/green] {res['root']}")
    console.print(f"Config: {res['config_path']} (created={res['config_created']})")


@app.command()
def doctor(
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="指定 policy.yaml 路径"),
    as_json: bool = typer.Option(False, "--json", help="输出结构化 JSON"),
) -> None:
    """检查 OpenList、aria2c、SQLite 索引与安全区配置健康状态。"""
    with PanFactory(config_path=config) as f:
        res = f.doctor()
    if as_json:
        _emit_json(res)
        return
    console.print(f"[bold]Config:[/bold] {res['config_path']} (exists={res['config_exists']})")
    console.print(f"[bold]DB:[/bold]     {res['db_path']}")
    ol = res["openlist"]
    a2 = res["aria2"]
    console.print(
        f"[bold]OpenList:[/bold] {'[green]OK[/green]' if ol['ok'] else '[red]DOWN[/red]'} "
        f"({ol.get('base_url')} mount={ol.get('mount_path', '')}) {ol.get('error', '')}"
    )
    console.print(
        f"[bold]aria2c:[/bold]   {'[green]OK[/green]' if a2['ok'] else '[yellow]OFFLINE (will use direct fallback)[/yellow]'} "
        f"({a2.get('rpc_url')}) {a2.get('version', a2.get('error', ''))}"
    )
    idx = res["index"]
    console.print(
        f"[bold]Index:[/bold]    {idx['files']} files, {idx['dirs']} dirs, {_fmt_bytes(idx['total_bytes'])}"
    )
    console.print(f"[bold]Excluded:[/bold] {res['scan_scope']['exclude_paths']}")
    console.print(f"[bold]Shallow:[/bold]  {res['scan_scope']['shallow_paths']}")
    console.print(f"[bold]Active Write Zones:[/bold] {res['zones']['active_paths']}")


# ---------- Selective Scan Scope CLI ----------


@ignore_app.command("list")
def ignore_list(
    config: Optional[Path] = typer.Option(None, "--config", "-c"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """查看当前扫描排除规则、浅扫目录与白名单配置。"""
    with PanFactory(config_path=config) as f:
        scope = f.get_scan_scope()
    if as_json:
        _emit_json(scope)
        return
    console.print("[bold]include_only (白名单，空=全盘):[/bold]", scope["include_only"])
    console.print("[bold]exclude_paths (彻底不扫):[/bold]", scope["exclude_paths"])
    console.print("[bold]exclude_names (按名跳过):[/bold]", scope["exclude_names"])
    console.print("[bold]exclude_globs (通配跳过):[/bold]", scope["exclude_globs"])
    console.print("[bold]shallow_paths (浅扫限深):[/bold]", scope["shallow_paths"])


@ignore_app.command("add")
def ignore_add(
    path: str = typer.Argument(..., help="要排除的网盘目录，如 '/来自：iPhone'"),
    purge: bool = typer.Option(False, "--purge", help="同时从本地 SQLite 清理该目录下已索引的数据"),
    config: Optional[Path] = typer.Option(None, "--config", "-c"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """添加一个不扫描的网盘目录。"""
    with PanFactory(config_path=config) as f:
        res = f.add_exclude_path(path, purge_index=purge)
    if as_json:
        _emit_json(res)
        return
    console.print(f"[green]Excluded[/green] {res['path']} (added={res['added']})")
    if res["purged"]:
        console.print(f"Purged from index: {res['purged']}")


@ignore_app.command("remove")
def ignore_remove(
    path: str = typer.Argument(..., help="取消排除的网盘目录"),
    config: Optional[Path] = typer.Option(None, "--config", "-c"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """移除一个排除目录。"""
    with PanFactory(config_path=config) as f:
        res = f.remove_exclude_path(path)
    if as_json:
        _emit_json(res)
        return
    console.print(f"Removed {res['path']}: {res['removed']}")


@ignore_app.command("add-glob")
def ignore_add_glob(
    pattern: str = typer.Argument(..., help="Glob 排除模式，如 '**/旧备份/**'"),
    config: Optional[Path] = typer.Option(None, "--config", "-c"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """添加一条 Glob 排除规则。"""
    with PanFactory(config_path=config) as f:
        res = f.add_exclude_glob(pattern)
    if as_json:
        _emit_json(res)
        return
    console.print(f"Added glob {res['pattern']}: {res['added']}")


@shallow_app.command("set")
def shallow_set(
    path: str = typer.Argument(..., help="浅扫目录，如 '/影视'"),
    depth: int = typer.Argument(..., help="相对最大层数（0=只记该目录本身，1=只看一级子项）"),
    config: Optional[Path] = typer.Option(None, "--config", "-c"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """设置某个目录为浅扫模式（保留顶层可见性，不深钻底层文件）。"""
    with PanFactory(config_path=config) as f:
        res = f.set_shallow_path(path, depth)
    if as_json:
        _emit_json(res)
        return
    console.print(f"[green]Shallow cap set:[/green] {res['path']} -> max_rel_depth={res['max_rel_depth']}")


@shallow_app.command("remove")
def shallow_remove(
    path: str = typer.Argument(..., help="取消浅扫限制的目录"),
    config: Optional[Path] = typer.Option(None, "--config", "-c"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """移除浅扫目录限制。"""
    with PanFactory(config_path=config) as f:
        res = f.remove_shallow_path(path)
    if as_json:
        _emit_json(res)
        return
    console.print(f"Removed shallow cap for {res['path']}: {res['removed']}")


@app.command("include-only")
def include_only_cmd(
    paths: list[str] = typer.Argument(None, help="只扫这些目录；不传参数则恢复全盘模式"),
    clear: bool = typer.Option(False, "--clear", help="清空白名单，恢复全盘扫描模式"),
    config: Optional[Path] = typer.Option(None, "--config", "-c"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """设置扫描白名单（仅扫指定目录子树）或恢复全盘模式。"""
    target_paths = [] if clear else (paths or [])
    with PanFactory(config_path=config) as f:
        res = f.set_include_only(target_paths)
    if as_json:
        _emit_json(res)
        return
    mode = "全盘模式" if not res["include_only"] else f"白名单模式: {res['include_only']}"
    console.print(f"[green]Updated scan scope ->[/green] {mode}")


# ---------- Scan / Search / Audit ----------


@app.command()
def scan(
    path: Optional[str] = typer.Argument(None, help="起始扫描路径（默认按 policy.yaml 中的 scan.root）"),
    depth: Optional[int] = typer.Option(None, "--depth", "-d", help="最大扫描深度（推荐首次先跑 --depth 2 速览全盘）"),
    resume: bool = typer.Option(False, "--resume", help="从上次中断的队列断点续扫"),
    refresh: bool = typer.Option(False, "--refresh", help="强制 OpenList 刷新远端目录缓存"),
    qps: Optional[float] = typer.Option(None, "--qps", help="覆盖扫描速率上限（req/s）"),
    max_dirs: Optional[int] = typer.Option(None, "--max-dirs", help="单次最多扫描多少个目录"),
    config: Optional[Path] = typer.Option(None, "--config", "-c"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """限速断点续扫网盘目录到本地 SQLite（严格遵循排除与浅扫规则）。"""
    def _progress(info: dict[str, Any]) -> None:
        if not as_json and info["dirs_scanned"] % 10 == 0:
            console.print(
                f"  [dim]scanned={info['dirs_scanned']} dirs | files={info['files_indexed']} | "
                f"excluded={info['skipped_excluded']} | at {info['current_path']}[/dim]"
            )

    with PanFactory(config_path=config) as f:
        res = f.scan(
            start_path=path,
            max_depth=depth,
            resume=resume,
            refresh=refresh,
            qps=qps,
            max_dirs=max_dirs,
            on_progress=_progress,
        )
    if as_json:
        _emit_json(res)
        return
    console.print(
        f"[green]Scan finished in {res['elapsed_seconds']}s[/green]: "
        f"dirs_scanned={res['dirs_scanned']}, files_indexed={res['files_indexed']}, "
        f"skipped_excluded={res['skipped_excluded']}, skipped_shallow={res['skipped_shallow']}, "
        f"pending_remaining={res['pending_remaining']}"
    )
    if res["errors"]:
        console.print(f"[yellow]Errors ({len(res['errors'])}):[/yellow] {res['errors'][:5]}")


@app.command()
def search(
    query: str = typer.Argument("", help="搜索关键词（支持中文子串、多词空格 AND）"),
    prefix: Optional[str] = typer.Option(None, "--prefix", "-p", help="限定目录前缀"),
    ext: Optional[str] = typer.Option(None, "--ext", "-e", help="限定扩展名，如 pdf / .docx"),
    tier: Optional[str] = typer.Option(None, "--tier", help="资产分级: A_DOC / B_ARCHIVE / C_MEDIA / D_NOISE"),
    only_files: bool = typer.Option(False, "--files", help="只看文件"),
    only_dirs: bool = typer.Option(False, "--dirs", help="只看目录"),
    include_noise: bool = typer.Option(False, "--include-noise", help="包含噪声文件（相册/备份碎片）"),
    no_zip: bool = typer.Option(False, "--no-zip", help="不检索已透视的 ZIP 包内文件名"),
    limit: int = typer.Option(30, "--limit", "-n", help="最多返回条数"),
    config: Optional[Path] = typer.Option(None, "--config", "-c"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """毫秒级本地 SQLite FTS5 全盘检索（零网络请求）。"""
    with PanFactory(config_path=config) as f:
        res = f.search(
            query=query,
            prefix=prefix,
            ext=ext,
            tier=tier,
            only_files=only_files,
            only_dirs=only_dirs,
            include_noise=include_noise,
            include_zip=not no_zip,
            limit=limit,
        )
    if as_json:
        _emit_json(res)
        return

    table = Table(title=f"Search: {query or '*'} ({res['count']} hits)")
    table.add_column("Tier", style="cyan", no_wrap=True)
    table.add_column("Size", justify="right", no_wrap=True)
    table.add_column("Path", style="white")
    for item in res["results"]:
        sz = "<DIR>" if item["is_dir"] else _fmt_bytes(item["size"])
        table.add_row(item["tier"], sz, item["path"])
    console.print(table)

    if res["zip_hits"]:
        ztable = Table(title=f"ZIP Inner Hits ({res['zip_hits_count']})")
        ztable.add_column("Size", justify="right", no_wrap=True)
        ztable.add_column("Spec (pass directly to `bdx fetch`)")
        for zh in res["zip_hits"]:
            ztable.add_row(_fmt_bytes(zh["uncompressed_size"]), zh["spec"])
        console.print(ztable)


@app.command()
def audit(
    top_dirs: int = typer.Option(15, "--top-dirs"),
    top_duplicates: int = typer.Option(20, "--top-duplicates"),
    config: Optional[Path] = typer.Option(None, "--config", "-c"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """0 流量全盘体检报告（分层占比、Top 占用目录、MD5 重复大文件）。"""
    with PanFactory(config_path=config) as f:
        res = f.audit(top_dirs=top_dirs, top_duplicates=top_duplicates)
    if as_json:
        _emit_json(res)
        return

    console.print(
        f"[bold]Total:[/bold] {res['files']} files, {res['dirs']} dirs, "
        f"{_fmt_bytes(res['total_bytes'])} (noise={res['noise_files']}, peeked_zips={res['peeked_zip_archives']})"
    )
    t_tier = Table(title="By Asset Tier")
    t_tier.add_column("Tier")
    t_tier.add_column("Files", justify="right")
    t_tier.add_column("Size", justify="right")
    for row in res["by_tier"]:
        t_tier.add_row(row["tier"], str(row["files"]), _fmt_bytes(row["bytes"]))
    console.print(t_tier)

    t_dir = Table(title="Top Folders")
    t_dir.add_column("Folder")
    t_dir.add_column("Files", justify="right")
    t_dir.add_column("Size", justify="right")
    for row in res["top_folders"]:
        t_dir.add_row(row["folder"], str(row["files"]), _fmt_bytes(row["bytes"]))
    console.print(t_dir)

    if res["duplicate_groups"]:
        console.print(
            f"[yellow]Duplicates (Top {len(res['duplicate_groups'])} groups, "
            f"reclaimable {_fmt_bytes(res['duplicate_reclaimable_bytes_top'])}):[/yellow]"
        )
        for dup in res["duplicate_groups"][:10]:
            console.print(f"  - {_fmt_bytes(dup['size'])} x{dup['copies']}: {', '.join(dup['paths'])}")


# ---------- Peek & Fetch ----------


@app.command()
def peek(
    path: str = typer.Argument(..., help="文档或 .zip 压缩包的网盘路径"),
    max_chars: int = typer.Option(6000, "--max-chars"),
    refresh: bool = typer.Option(False, "--refresh", help="忽略缓存重新提取"),
    config: Optional[Path] = typer.Option(None, "--config", "-c"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """低成本预览：.zip 走 Range 零流量看包内目录；文档拉入 LRU 缓存提取文本预览。"""
    with PanFactory(config_path=config) as f:
        res = f.peek(path, max_chars=max_chars, refresh=refresh)
    if as_json:
        _emit_json(res)
        return
    if "entries" in res:
        console.print(
            f"[green]ZIP Peek[/green] {res['archive_path']} "
            f"(entries={res['entry_count']}, cache_hit={res['cache_hit']}, "
            f"bytes_transferred={res.get('bytes_transferred', 0)})"
        )
        for e in res["entries"][:50]:
            console.print(f"  {_fmt_bytes(e['uncompressed_size']):>9}  {e['inner_path']}")
    else:
        console.print(
            f"[green]Doc Peek[/green] {res['pan_path']} (cache_hit={res['cache_hit']}, chars={res['chars']})"
        )
        console.print(res["preview"])


@app.command("peek-zip")
def peek_zip_cmd(
    archive_path: str = typer.Argument(..., help="远程 .zip 文件路径"),
    refresh: bool = typer.Option(False, "--refresh"),
    limit: int = typer.Option(200, "--limit"),
    config: Optional[Path] = typer.Option(None, "--config", "-c"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """通过 HTTP Range（仅 ~64KB）透视远程大 .zip 内部目录并写入本地索引。"""
    with PanFactory(config_path=config) as f:
        res = f.peek_zip(archive_path, refresh=refresh, limit=limit)
    if as_json:
        _emit_json(res)
        return
    console.print(
        f"[green]ZIP Central Directory[/green] {res['archive_path']} "
        f"(entries={res['entry_count']}, transferred={_fmt_bytes(res.get('bytes_transferred', 0))})"
    )
    for e in res["entries"]:
        console.print(f"  {_fmt_bytes(e['uncompressed_size']):>9}  {e['inner_path']}")


@app.command()
def fetch(
    specs: list[str] = typer.Argument(..., help="网盘路径，或 '压缩包.zip::内部/文件.pdf' 单文件提取"),
    to: Optional[Path] = typer.Option(None, "--to", "-o", help="本地目标文件夹"),
    via: str = typer.Option("auto", "--via", help="下载引擎: auto | aria2 | direct"),
    no_wait: bool = typer.Option(False, "--no-wait", help="推给 aria2 队列后立刻返回 GID"),
    config: Optional[Path] = typer.Option(None, "--config", "-c"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """实时换取 SVIP 直链，通过 aria2c 满速下载指定文件（支持 ZIP 单文件 Range 提取）。"""
    with PanFactory(config_path=config) as f:
        res = f.fetch_many(specs, dest_dir=to, via=via, wait=not no_wait)
    if as_json:
        _emit_json(res)
        return
    for item in res["results"]:
        console.print(f"[green]OK[/green] [{item.get('engine', item['mode'])}] {item['spec']} -> {item['local_path']}")
    for err in res["errors"]:
        console.print(f"[red]ERR[/red] {err['spec']}: {err['error']}")


# ---------- Safe Organize (Dry-Run -> Apply -> Rollback) ----------


@app.command()
def plan(
    target: Optional[str] = typer.Option(None, "--target", "-t", help="按规则扫描的目标前缀目录"),
    spec: Optional[Path] = typer.Option(None, "--spec", help="自定义 JSON 动作清单文件"),
    config: Optional[Path] = typer.Option(None, "--config", "-c"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """生成 Dry-Run 整理计划（不改动云端文件，严格校验 FROZEN/ACTIVE 保护区）。"""
    actions = None
    if spec:
        actions = json.loads(spec.read_text(encoding="utf-8"))
    with PanFactory(config_path=config) as f:
        res = f.plan_organize(target_prefix=target, actions=actions)
    if as_json:
        _emit_json(res)
        return
    console.print(
        f"[bold]Plan {res['plan_id']}[/bold]: actions={res['action_count']}, "
        f"conflicts={res['conflict_count']}, rejected={res['rejected_count']}"
    )
    for act in res["actions"]:
        flag = " [red][CONFLICT][/red]" if act["conflict"] else ""
        console.print(f"  [{act['op']}] {act['src']} -> {act['dst']} ({act['rule']}){flag}")
    for rej in res["rejected"]:
        console.print(f"  [yellow][REJECTED][/yellow] {rej.get('src')} ({rej['reason']})")


@app.command()
def apply(
    plan_id: str = typer.Argument(..., help="Dry-Run 生成的 plan_id"),
    allow_conflicts: bool = typer.Option(False, "--allow-conflicts", help="不跳过存在目标冲突的项"),
    config: Optional[Path] = typer.Option(None, "--config", "-c"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """执行已预览的整理计划（全程记回滚日志）。"""
    with PanFactory(config_path=config) as f:
        res = f.apply_plan(plan_id, skip_conflicts=not allow_conflicts)
    if as_json:
        _emit_json(res)
        return
    console.print(
        f"[green]Applied {plan_id}[/green]: executed={res['executed_count']}, "
        f"skipped={res['skipped_count']}, errors={res['error_count']}"
    )


@app.command()
def rollback(
    plan_id: str = typer.Argument(..., help="要撤销的 plan_id"),
    config: Optional[Path] = typer.Option(None, "--config", "-c"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """按逆序撤销指定计划的所有移动/重命名操作。"""
    with PanFactory(config_path=config) as f:
        res = f.rollback_plan(plan_id)
    if as_json:
        _emit_json(res)
        return
    console.print(
        f"[green]Rollback {plan_id}[/green]: reverted={res['reverted_count']}, errors={res['error_count']}"
    )


# ---------- MCP Server ----------


@app.command("mcp")
def mcp_cmd(
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="指定 policy.yaml 路径"),
) -> None:
    """启动 Stdio MCP Server，供 Antigravity / Claude Code / Cursor / Codex 直接接入。"""
    run_mcp_server(config_path=config)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
