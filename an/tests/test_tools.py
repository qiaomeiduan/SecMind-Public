from __future__ import annotations

from pathlib import Path
import json

import pytest

from security_agent.schemas import InputArtifact, ToolContext, ToolStatus
from security_agent.mcp_generated import GeneratedMCPStore, GeneratedToolProposal
from security_agent.tools import BanditTool, PenetrationModuleTool, WorkspaceSecurityAuditTool


@pytest.mark.asyncio
async def test_bandit_tool_produces_evidence(tmp_path: Path) -> None:
    source = tmp_path / "bad.py"
    source.write_text("import subprocess\nsubprocess.Popen('echo unsafe', shell=True)\n", encoding="utf-8")
    result = await BanditTool().invoke(
        {"target": "."},
        ToolContext(
            run_id="run",
            step_id="step",
            workspace=str(tmp_path),
            allowed_paths=[str(tmp_path)],
        ),
    )
    assert result.status == ToolStatus.SUCCESS
    assert result.data["findings"]
    assert result.evidence
    assert result.data["findings"][0]["evidence_ids"]


@pytest.mark.asyncio
async def test_bandit_tool_rejects_scope_escape(tmp_path: Path) -> None:
    outside = tmp_path.parent
    result = await BanditTool().invoke(
        {"target": str(outside)},
        ToolContext(
            run_id="run",
            step_id="step",
            workspace=str(tmp_path),
            allowed_paths=[str(tmp_path)],
        ),
    )
    assert result.status == ToolStatus.DENIED


@pytest.mark.asyncio
async def test_workspace_audit_reads_java_and_reports_coverage(tmp_path: Path) -> None:
    source = tmp_path / "Main.java"
    source.write_text(
        '@RequestParam String input; runtimeServices.parse(new StringReader(input), "home");',
        encoding="utf-8",
    )
    result = await WorkspaceSecurityAuditTool().invoke(
        {"target": "."},
        ToolContext(run_id="run", step_id="step", workspace=str(tmp_path), allowed_paths=[str(tmp_path)]),
    )
    assert result.status == ToolStatus.SUCCESS
    assert result.data["coverage"]["scanned_files"] == ["Main.java"]
    assert result.data["findings"][0]["rule_id"] == "AUDIT-JAVA-SSTI"
    assert result.evidence


@pytest.mark.asyncio
async def test_workspace_audit_does_not_claim_success_without_coverage(tmp_path: Path) -> None:
    (tmp_path / "font.ttf").write_bytes(b"\x00\x01binary")
    result = await WorkspaceSecurityAuditTool().invoke(
        {"target": "."},
        ToolContext(run_id="run", step_id="step", workspace=str(tmp_path), allowed_paths=[str(tmp_path)]),
    )
    assert result.status == ToolStatus.ERROR
    assert result.error_code == "NO_AUDIT_COVERAGE"
    assert result.data["coverage"]["scanned_file_count"] == 0


@pytest.mark.asyncio
async def test_workspace_audit_reads_utf8_text_with_opaque_suffix(tmp_path: Path) -> None:
    (tmp_path / "artifact_01.og").write_text("\n", encoding="utf-8")
    (tmp_path / "artifact_02.og").write_text(
        "config interface 'lan'\n option proto 'dhcp'\n",
        encoding="utf-8",
    )
    result = await WorkspaceSecurityAuditTool().invoke(
        {"target": "."},
        ToolContext(run_id="run", step_id="step", workspace=str(tmp_path), allowed_paths=[str(tmp_path)]),
    )
    assert result.status == ToolStatus.SUCCESS
    assert result.data["coverage"]["scanned_file_count"] == 2
    assert result.data["coverage"]["skipped_file_count"] == 0


@pytest.mark.asyncio
async def test_public_workbench_disables_external_submission(tmp_path: Path) -> None:
    result = await PenetrationModuleTool().invoke(
        {}, ToolContext(run_id="test", step_id="test", workspace=str(tmp_path), allowed_paths=[str(tmp_path)])
    )
    assert result.status == ToolStatus.ERROR
    assert result.error_code == "MODULE_DISABLED"


@pytest.mark.asyncio
async def test_workspace_audit_reuses_generated_mcp_adapter(tmp_path: Path) -> None:
    sample = tmp_path / "sample.dat"
    sample.write_bytes(b"HEADER\x00FLAG=demo-value\x00END")
    mcp_root = tmp_path / "mcp"
    GeneratedMCPStore(mcp_root).save(
        GeneratedToolProposal(
            tool_id="dat-strings",
            name="DAT 字符串提取器",
            description="提取未知 DAT 文件中的可打印字符串",
            file_extensions=[".dat"],
            operation="binary_strings",
            rationale="扫描器无法识别 DAT 文件，需要只读字符串提取。",
        ),
        source_run_id="run",
    )
    result = await WorkspaceSecurityAuditTool().invoke(
        {"target": "."},
        ToolContext(
            run_id="run",
            step_id="step",
            workspace=str(tmp_path),
            allowed_paths=[str(tmp_path)],
            mcp_generated_root=str(mcp_root),
        ),
    )
    assert result.status == ToolStatus.SUCCESS
    assert result.data["coverage"]["generated_tools_used"] == ["dat-strings"]
    assert result.evidence[0].source == "generated-mcp:dat-strings"
