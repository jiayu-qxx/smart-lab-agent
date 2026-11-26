"""Run with python -m unittest discover -s tests -v.

Set LAB_AGENT_TEST_MYSQL=1 to also verify real MySQL concurrency. Those tests
create an isolated temporary database and remove it after the suite.
"""

import os
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from datetime import datetime, timedelta
from pathlib import Path
from threading import Barrier, Event
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from chromadb.api.types import EmbeddingFunction
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.reservation import router
from app.api.ai import router as ai_router
from app.common.exceptions import BusinessException, business_exception_handler
from app.database import Base, engine as project_engine, get_db
from app.dependencies.auth import get_current_user
from app.models.equipment import Equipment
from app.models.lab import Lab
from app.models.reservation import Reservation
from app.models.reservation_request import ReservationRequest
from app.models.user import User
from app.schemas.reservation import ReservationCreateRequest
from app.services import agent_service, agent_tools, kb_service, reservation_service


class ToolChatModel(FakeMessagesListChatModel):
    def bind_tools(self, tools):
        return self


class FailAfterToolModel(ToolChatModel):
    def _generate(self, *args, **kwargs):
        if self.i == 1:
            raise RuntimeError("模拟预约提交后模型响应中断")
        return super()._generate(*args, **kwargs)


class TestEmbeddingFunction(EmbeddingFunction):
    def __init__(self):
        self.fail = False

    def __call__(self, input):
        if self.fail:
            raise RuntimeError("模拟向量化失败")
        return [[1.0, 0.5, 0.2, 0.1] for _ in input]

    @staticmethod
    def name():
        return "lab-agent-test"

    def get_config(self):
        return {}

    @staticmethod
    def build_from_config(config):
        return TestEmbeddingFunction()


class ReservationSafetyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = create_engine("sqlite://", poolclass=StaticPool,
                                   connect_args={"check_same_thread": False})
        Base.metadata.create_all(cls.engine)
        cls.sessions = sessionmaker(bind=cls.engine, autoflush=False)

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()

    def setUp(self):
        with self.sessions.begin() as db:
            for table in reversed(Base.metadata.sorted_tables):
                db.execute(table.delete())
            users = [User(username=f"student{i}", password="unused", name=f"学生{i}",
                          role="student", status=1) for i in range(2)]
            labs = [Lab(name=f"实验室{i}", status=1, open_time="08:00", close_time="20:00")
                    for i in range(2)]
            db.add_all(users + labs)
            db.flush()
            equipment = Equipment(lab_id=labs[0].id, name="设备", status=1)
            db.add(equipment)
            db.flush()
            self.user_ids = [user.id for user in users]
            self.lab_ids = [lab.id for lab in labs]
            self.equipment_id = equipment.id
        self.day = (datetime.now() + timedelta(days=2)).strftime("%Y-%m-%d")

    def data(self, request_id="request-1", **changes):
        payload = dict(lab_id=self.lab_ids[0], date=self.day, start_time="14:00",
                       end_time="16:00", request_id=request_id)
        payload.update(changes)
        return ReservationCreateRequest(**payload)

    def create(self, data=None, user_index=0):
        with self.sessions() as db:
            user = db.get(User, self.user_ids[user_index])
            return reservation_service.create_reservation(db, user, data or self.data())

    def test_retry_returns_original_and_survives_cancel(self):
        first = self.create()
        self.assertEqual(first, self.create())
        with self.sessions() as db:
            user = db.get(User, self.user_ids[0])
            reservation_service.cancel_reservation(db, user, first["reservation_id"])
            reservation_service.cancel_reservation(db, user, first["reservation_id"])
        replay = self.create()
        self.assertEqual(replay["reservation_id"], first["reservation_id"])
        self.assertEqual(replay["status"], 3)
        second = self.create(self.data("new-request"))
        self.assertNotEqual(second["reservation_id"], first["reservation_id"])

    def test_same_key_with_different_payload_is_rejected(self):
        self.create()
        with self.assertRaisesRegex(BusinessException, "同一请求ID"):
            self.create(self.data(start_time="16:00", end_time="17:00"))

    def test_conflict_then_same_key_can_retry_after_cancellation(self):
        first = self.create()
        with self.assertRaisesRegex(BusinessException, "已预约"):
            self.create(self.data("other-user"), user_index=1)
        with self.sessions() as db:
            self.assertEqual(db.query(ReservationRequest).count(), 1)
            user = db.get(User, self.user_ids[0])
            reservation_service.cancel_reservation(db, user, first["reservation_id"])
        self.create(self.data("other-user"), user_index=1)

    def test_same_key_is_scoped_to_user(self):
        self.create()
        self.create(self.data(start_time="16:00", end_time="17:00"), user_index=1)
        with self.sessions() as db:
            self.assertEqual(db.query(ReservationRequest).count(), 2)

    def test_adjacent_times_and_legacy_retry(self):
        first = self.create(self.data(None))
        self.assertEqual(first, self.create(self.data(None)))
        self.create(self.data("adjacent", start_time="16:00", end_time="17:00"))

    def test_equal_times_and_wrong_lab_are_rejected(self):
        with self.assertRaisesRegex(BusinessException, "必须晚于"):
            self.create(self.data(end_time="14:00"))
        with self.assertRaisesRegex(BusinessException, "不属于"):
            self.create(self.data(lab_id=self.lab_ids[1], equipment_id=self.equipment_id))

    def test_failed_commit_rolls_back_request_and_reservation(self):
        with self.sessions() as db:
            user = db.get(User, self.user_ids[0])
            with patch.object(db, "commit", side_effect=RuntimeError("模拟提交前故障")):
                with self.assertRaises(RuntimeError):
                    reservation_service.create_reservation(db, user, self.data())
        with self.sessions() as db:
            self.assertEqual(db.query(Reservation).count(), 0)
            self.assertEqual(db.query(ReservationRequest).count(), 0)
        self.create()

    def test_audit_retry_and_conflicting_decision(self):
        result = self.create()
        with self.sessions() as db:
            reservation_service.audit_reservation(db, result["reservation_id"], 1)
            reservation_service.audit_reservation(db, result["reservation_id"], 1)
            with self.assertRaises(BusinessException):
                reservation_service.audit_reservation(db, result["reservation_id"], 2)

    def test_agent_tool_reuses_turn_id(self):
        with self.sessions() as db:
            user = db.get(User, self.user_ids[0])
            tools = agent_tools.build_tools(db, user, "same-turn")
        tool = next(tool for tool in tools if tool.name == "create_lab_reservation")
        arguments = self.data().model_dump(exclude={"request_id"})
        with patch.object(agent_tools, "SessionLocal", self.sessions):
            first = tool.invoke(arguments)
            self.assertEqual(first, tool.invoke(arguments))
        with self.sessions() as db:
            self.assertEqual(db.query(Reservation).count(), 1)

    def test_normal_http_entry_returns_original_result(self):
        app = FastAPI()
        app.include_router(router, prefix="/api")
        app.add_exception_handler(BusinessException, business_exception_handler)

        def session_dependency():
            with self.sessions() as db:
                yield db

        def user_dependency():
            with self.sessions() as db:
                return db.get(User, self.user_ids[0])

        app.dependency_overrides[get_db] = session_dependency
        app.dependency_overrides[get_current_user] = user_dependency
        with TestClient(app) as client:
            payload = self.data().model_dump()
            first = client.post("/api/reservation", json=payload)
            second = client.post("/api/reservation", json=payload)
            self.assertEqual(first.status_code, 200)
            self.assertEqual(first.json()["code"], 200)
            self.assertEqual(first.json(), second.json())

    def test_stream_retry_after_committed_tool_creates_once(self):
        app = FastAPI()
        app.include_router(ai_router, prefix="/api")

        def session_dependency():
            with self.sessions() as db:
                yield db

        def user_dependency():
            with self.sessions() as db:
                return db.get(User, self.user_ids[0])

        app.dependency_overrides[get_db] = session_dependency
        app.dependency_overrides[get_current_user] = user_dependency
        tool_call = AIMessage(content="", tool_calls=[{
            "name": "create_lab_reservation",
            "args": self.data().model_dump(exclude={"request_id"}),
            "id": "call-test",
            "type": "tool_call",
        }])
        responses = [tool_call, AIMessage(content="预约已提交，请等待审核")]
        models = [FailAfterToolModel(responses=responses), ToolChatModel(responses=responses)]

        def events(response):
            return [json.loads(line[6:]) for line in response.text.splitlines()
                    if line.startswith("data: ")]

        with TestClient(app) as client, \
                patch.object(agent_tools, "SessionLocal", self.sessions), \
                patch.object(agent_service, "ChatOpenAI", side_effect=models):
            payload = {"request_id": "stream-retry", "messages": [
                {"role": "user", "content": "确认预约"}
            ]}
            first = events(client.post("/api/ai/chat/stream", json=payload))
            self.assertEqual(first[-1]["type"], "error")
            with self.sessions() as db:
                self.assertEqual(db.query(Reservation).count(), 1)
            second = events(client.post("/api/ai/chat/stream", json=payload))
            self.assertEqual(second[-1]["type"], "done")
            self.assertTrue(any(event["type"] == "token" for event in second))
            with self.sessions() as db:
                self.assertEqual(db.query(Reservation).count(), 1)


@unittest.skipUnless(os.getenv("LAB_AGENT_TEST_MYSQL") == "1", "enable MySQL integration tests")
class MySQLConcurrencyTests(ReservationSafetyTests):
    @classmethod
    def setUpClass(cls):
        cls.database_name = "lab_agent_test_" + uuid4().hex
        cls.admin = create_engine(project_engine.url, isolation_level="AUTOCOMMIT")
        with cls.admin.connect() as connection:
            connection.execute(text(f"CREATE DATABASE `{cls.database_name}` CHARACTER SET utf8mb4"))
        cls.engine = create_engine(project_engine.url.set(database=cls.database_name))
        Base.metadata.create_all(cls.engine)
        cls.sessions = sessionmaker(bind=cls.engine, autoflush=False)

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        with cls.admin.connect() as connection:
            connection.execute(text(f"DROP DATABASE `{cls.database_name}`"))
        cls.admin.dispose()

    def test_concurrent_same_request_creates_one_record(self):
        barrier = Barrier(2)

        def submit():
            with self.sessions() as db:
                user = db.get(User, self.user_ids[0])
                barrier.wait(timeout=10)
                return reservation_service.create_reservation(db, user, self.data())

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: submit(), range(2)))
        self.assertEqual(results[0], results[1])
        with self.sessions() as db:
            self.assertEqual(db.query(Reservation).count(), 1)
            self.assertEqual(db.query(ReservationRequest).count(), 1)

    def test_concurrent_conflict_allows_one_user(self):
        barrier = Barrier(2)

        def submit(index):
            with self.sessions() as db:
                user = db.get(User, self.user_ids[index])
                barrier.wait(timeout=10)
                try:
                    reservation_service.create_reservation(db, user, self.data(f"parallel-{index}"))
                    return "success"
                except BusinessException as exc:
                    self.assertIn("已预约", exc.message)
                    return "conflict"

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(submit, range(2)))
        self.assertCountEqual(results, ["success", "conflict"])

    def test_creation_waits_for_resource_lock(self):
        entered = Event()

        def submit():
            entered.set()
            return self.create()

        with ThreadPoolExecutor(max_workers=1) as pool, self.sessions() as locker:
            locker.query(Lab).filter(Lab.id == self.lab_ids[0]).with_for_update().one()
            future = pool.submit(submit)
            self.assertTrue(entered.wait(timeout=5))
            try:
                with self.assertRaises(TimeoutError):
                    future.result(timeout=0.2)
            finally:
                locker.rollback()
            self.assertEqual(future.result(timeout=10)["status"], 0)


class KnowledgeChunkTests(unittest.TestCase):
    def test_long_markdown_preserves_headings_and_length(self):
        body = "操作腐蚀性试剂时必须佩戴护目镜。" * 90
        chunks = kb_service.split_markdown("# 安全规范\n\n## 防护要求\n\n" + body)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(chunk) <= kb_service.CHUNK_SIZE for chunk, _ in chunks))
        self.assertTrue(all(chunk.startswith("安全规范 / 防护要求") for chunk, _ in chunks))
        self.assertTrue(all(section == "安全规范 / 防护要求" for _, section in chunks))

    def test_empty_and_unheaded_documents(self):
        self.assertEqual(kb_service.split_markdown(""), [])
        self.assertEqual(kb_service.split_markdown("普通正文"), [("普通正文", "")])

    def test_actual_safety_document_is_split(self):
        source = kb_service.KB_DIR / "安全规范.md"
        chunks = kb_service.split_markdown(source.read_text(encoding="utf-8"))
        self.assertGreater(len(chunks), 1)
        self.assertTrue(any("饮食" in section for _, section in chunks))

    def test_index_changes_follow_file_updates_and_deletion(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            root = Path(directory)
            source = root / "kb"
            source.mkdir()
            document = source / "规则.md"
            document.write_text("# 原规则\n\n原来的内容。", encoding="utf-8")
            with patch.multiple(kb_service, KB_DIR=source, CHROMA_DIR=root / "vectors",
                                _collection=None, _collection_signature=None), \
                    patch.object(kb_service, "get_embedding_fn", return_value=TestEmbeddingFunction()):
                first = kb_service.get_collcetion()
                self.assertEqual(first.count(), 1)
                self.assertIs(kb_service.get_collcetion(), first)
                document.write_text("# 新规则\n\n更新后的内容。", encoding="utf-8")
                second = kb_service.get_collcetion()
                self.assertNotEqual(first.name, second.name)
                self.assertIn("更新后的内容", second.get()["documents"][0])
                document.unlink()
                self.assertEqual(kb_service.get_collcetion().count(), 0)

    def test_failed_index_build_keeps_previous_version_and_can_retry(self):
        embedding = TestEmbeddingFunction()
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            root = Path(directory)
            source = root / "kb"
            source.mkdir()
            document = source / "规则.md"
            document.write_text("原内容", encoding="utf-8")
            with patch.multiple(kb_service, KB_DIR=source, CHROMA_DIR=root / "vectors",
                                _collection=None, _collection_signature=None), \
                    patch.object(kb_service, "get_embedding_fn", return_value=embedding):
                first = kb_service.get_collcetion()
                document.write_text("新内容", encoding="utf-8")
                embedding.fail = True
                with self.assertRaises(RuntimeError):
                    kb_service.get_collcetion()
                self.assertIs(kb_service._collection, first)
                embedding.fail = False
                second = kb_service.get_collcetion()
                self.assertIn("新内容", second.get()["documents"][0])
                self.assertEqual(second.count(), 1)


if __name__ == "__main__":
    unittest.main()
