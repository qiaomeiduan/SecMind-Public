from __future__ import annotations

import asyncio
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import UUID, uuid4

from security_agent.question_bank import QuestionBankService, QUESTION_TYPE_MODULES
from security_agent.schemas import (
    AttachmentRef,
    BatchCreateRequest,
    BatchStatus,
    BatchTaskStatus,
    TaskRequest,
    RunStatus,
)
from security_agent.service import RunService


TERMINAL_RUNS = {RunStatus.COMPLETED, RunStatus.PARTIAL, RunStatus.FAILED, RunStatus.DENIED}


class BatchError(ValueError):
    pass


class BatchService:
    """Durable batch coordinator built on top of the existing single-run service."""

    def __init__(self, settings: Any, question_banks: QuestionBankService, runs: RunService) -> None:
        self.settings = settings
        self.question_banks = question_banks
        self.runs = runs
        self.root = settings.run_root / "batches"
        self.root.mkdir(parents=True, exist_ok=True)
        self._tasks: set[asyncio.Task[Any]] = set()

    def create(self, request: BatchCreateRequest) -> dict[str, Any]:
        try:
            bank_id = str(UUID(request.question_bank_id))
        except ValueError as exc:
            raise BatchError("无效的题库 ID") from exc
        questions = self.question_banks.execution_questions(bank_id)
        ids = {q["id"] for q in questions}
        graph = {q["id"]: set(q.get("depends_on", [])) for q in questions}
        if any(dep not in ids for deps in graph.values() for dep in deps):
            raise BatchError("题目依赖引用了不存在的题目 ID")
        visiting: set[str] = set()
        visited: set[str] = set()
        def visit(node: str) -> None:
            if node in visiting:
                raise BatchError("题目依赖关系存在环")
            if node in visited:
                return
            visiting.add(node)
            for dep in graph[node]:
                visit(dep)
            visiting.remove(node)
            visited.add(node)
        for node in graph:
            visit(node)
        inspection = self.question_banks.get(bank_id)
        execution = inspection.get("formatted_metadata", {}).get("body", {}).get("execution", {})
        parallel = request.execution.parallel if request.execution.parallel is not None else bool(execution.get("parallel", False))
        max_concurrency = request.execution.max_concurrency or int(execution.get("max_concurrency", 1) or 1)
        if max_concurrency < 1 or max_concurrency > 64:
            raise BatchError("max_concurrency 超出范围")
        batch_id = str(uuid4())
        record = {
            "schema_version": "1.0",
            "batch_id": batch_id,
            "bank_id": bank_id,
            "status": BatchStatus.DISPATCHING.value,
            "parallel": parallel,
            "max_concurrency": max_concurrency,
            "created_at": datetime.now(UTC).isoformat(),
            "completed_at": None,
            "tasks": [],
        }
        self._save(record)
        for question in questions:
            task_id = str(uuid4())
            route = QUESTION_TYPE_MODULES.get(question["type"], "code_audit")
            task = {
                "task_id": task_id,
                "question_id": question["id"],
                "name": question["name"],
                "module_route": route,
                "depends_on": question.get("depends_on", []),
                "status": BatchTaskStatus.PENDING.value,
                "run_id": None,
                "root": question["root"],
                "workspace": f"batches/{batch_id}/tasks/{task_id}/input",
                "error": None,
                "result": None,
            }
            record["tasks"].append(task)
            self._write_task(batch_id, task)
        self._save(record)
        self._append_event(batch_id, "batch.created", {"question_count": len(questions)})
        self._spawn(self._dispatch(batch_id, questions, record))
        return self.get(batch_id)

    def get(self, batch_id: str) -> dict[str, Any]:
        path = self.root / f"{batch_id}.json"
        if not path.is_file():
            raise KeyError(batch_id)
        return json.loads(path.read_text(encoding="utf-8"))

    def list_tasks(self, batch_id: str) -> list[dict[str, Any]]:
        return self.get(batch_id).get("tasks", [])

    async def recover_incomplete(self) -> None:
        for path in self.root.glob("*.json"):
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
                if record.get("status") not in {BatchStatus.DISPATCHING.value, BatchStatus.RUNNING.value}:
                    continue
                questions = self.question_banks.execution_questions(record["bank_id"])
                self._spawn(self._dispatch(record["batch_id"], questions, record))
            except (OSError, ValueError, KeyError, BatchError):
                continue

    async def _dispatch(self, batch_id: str, questions: list[dict[str, Any]], record: dict[str, Any]) -> None:
        record = self.get(batch_id)
        record["status"] = BatchStatus.RUNNING.value
        self._save(record)
        sem = asyncio.Semaphore(int(record["max_concurrency"]) if record["parallel"] else 1)
        question_by_id = {q["id"]: q for q in questions}

        async def run_one(task: dict[str, Any]) -> None:
            dependencies = set(task.get("depends_on", []))
            while dependencies:
                current = self.get(batch_id)
                dependency_tasks = {item["question_id"]: item for item in current["tasks"]}
                if any(dependency_tasks.get(dep, {}).get("status") in {BatchTaskStatus.FAILED.value, BatchTaskStatus.DENIED.value, BatchTaskStatus.BLOCKED.value} for dep in dependencies):
                    task["status"] = BatchTaskStatus.BLOCKED.value
                    task["error"] = "依赖题目未成功完成"
                    self._update_task(batch_id, task)
                    return
                if all(dependency_tasks.get(dep, {}).get("status") in {BatchTaskStatus.SUCCEEDED.value, BatchTaskStatus.PARTIAL.value} for dep in dependencies):
                    break
                await asyncio.sleep(0.05)
            async with sem:
                if task["status"] in {BatchTaskStatus.SUCCEEDED.value, BatchTaskStatus.PARTIAL.value, BatchTaskStatus.DENIED.value}:
                    return
                question = question_by_id[task["question_id"]]
                task["status"] = BatchTaskStatus.QUEUED.value
                self._update_task(batch_id, task)
                try:
                    input_dir = self._materialize(record["bank_id"], batch_id, task["task_id"], question)
                    request = TaskRequest(
                        name=question["name"],
                        objective=question["objective"] or question["name"],
                        attachments=[AttachmentRef(ref=str(input_dir.relative_to(self.settings.input_root)), name=task["task_id"])],
                        target_scope=question.get("target_scope", []),
                        constraints=question.get("constraints", []),
                        expected_outputs=question.get("expected_outputs", ["security_report"]),
                        autonomy_policy="automatic",
                    )
                    run_id = task.get("run_id")
                    if not run_id:
                        run_id = self.runs.submit(request)
                    task["run_id"] = run_id
                    task["status"] = BatchTaskStatus.RUNNING.value
                    self._update_task(batch_id, task)
                    while True:
                        await asyncio.sleep(0.05)
                        state = self.runs.state(run_id)
                        if state.status in TERMINAL_RUNS:
                            task["status"] = {
                                RunStatus.COMPLETED: BatchTaskStatus.SUCCEEDED.value,
                                RunStatus.PARTIAL: BatchTaskStatus.PARTIAL.value,
                                RunStatus.DENIED: BatchTaskStatus.DENIED.value,
                                RunStatus.FAILED: BatchTaskStatus.FAILED.value,
                            }[state.status]
                            task["result"] = state.report.model_dump(mode="json") if state.report else None
                            task["error"] = state.last_error
                            self._update_task(batch_id, task)
                            self._export_run_events(batch_id, task["task_id"], run_id)
                            break
                except Exception as exc:
                    task["status"] = BatchTaskStatus.FAILED.value
                    task["error"] = f"{type(exc).__name__}: {exc}"
                    self._update_task(batch_id, task)
                self._append_event(batch_id, "task.completed", {"task_id": task["task_id"], "status": task["status"]})

        await asyncio.gather(*(run_one(task) for task in record["tasks"]))
        record = self.get(batch_id)
        statuses = [item["status"] for item in record["tasks"]]
        if all(status == BatchTaskStatus.SUCCEEDED.value for status in statuses):
            record["status"] = BatchStatus.COMPLETED.value
        elif any(status in {BatchTaskStatus.SUCCEEDED.value, BatchTaskStatus.PARTIAL.value} for status in statuses):
            record["status"] = BatchStatus.PARTIAL_FAILED.value
        else:
            record["status"] = BatchStatus.FAILED.value
        record["completed_at"] = datetime.now(UTC).isoformat()
        record["summary"] = {status: statuses.count(status) for status in sorted(set(statuses))}
        self._save(record)
        self._append_event(batch_id, "batch.completed", {"status": record["status"], "summary": record["summary"]})

    def _materialize(self, bank_id: str, batch_id: str, task_id: str, question: dict[str, Any]) -> Path:
        source_root = self.question_banks._workspace(bank_id) / "extracted"
        destination = self.settings.input_root / "batches" / batch_id / "tasks" / task_id / "input"
        if destination.exists():
            shutil.rmtree(destination)
        destination.mkdir(parents=True, exist_ok=True)
        task_root = self.root / batch_id / "tasks" / task_id
        (task_root / "evidence").mkdir(parents=True, exist_ok=True)
        (task_root / "events.jsonl").touch(exist_ok=True)
        root = PurePosixPath(question["root"])
        for item in question.get("files", []):
            source = source_root / PurePosixPath(item["path"])
            relative = PurePosixPath(item["path"]).relative_to(root)
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if not source.is_file() or source.is_symlink():
                raise BatchError(f"题目输入文件不可用：{item['path']}")
            shutil.copy2(source, target)
        return destination

    def _write_task(self, batch_id: str, task: dict[str, Any]) -> None:
        task_root = self.root / batch_id / "tasks" / task["task_id"]
        task_root.mkdir(parents=True, exist_ok=True)
        (task_root / "task.json").write_text(json.dumps(task, ensure_ascii=False, indent=2), encoding="utf-8")
        (task_root / "status.json").write_text(
            json.dumps({"task_id": task["task_id"], "question_id": task["question_id"], "status": task["status"], "run_id": task.get("run_id"), "error": task.get("error")}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        if task.get("result") is not None:
            (task_root / "result.json").write_text(json.dumps(task["result"], ensure_ascii=False, indent=2), encoding="utf-8")

    def _update_task(self, batch_id: str, task: dict[str, Any]) -> None:
        self._write_task(batch_id, task)
        record = self.get(batch_id)
        for index, item in enumerate(record["tasks"]):
            if item["task_id"] == task["task_id"]:
                record["tasks"][index] = task
                break
        self._save(record)

    def _save(self, record: dict[str, Any]) -> None:
        path = self.root / f"{record['batch_id']}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)

    def _append_event(self, batch_id: str, event_type: str, payload: dict[str, Any]) -> None:
        path = self.root / batch_id / "batch-events.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"timestamp": datetime.now(UTC).isoformat(), "type": event_type, **payload}, ensure_ascii=False) + "\n")

    def _export_run_events(self, batch_id: str, task_id: str, run_id: str) -> None:
        path = self.root / batch_id / "tasks" / task_id / "events.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as stream:
            for event in self.runs.ledger.events(run_id, limit=1_000_000):
                stream.write(event.model_dump_json() + "\n")

    def _spawn(self, coroutine: Any) -> None:
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def shutdown(self) -> None:
        for task in tuple(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*tuple(self._tasks), return_exceptions=True)
