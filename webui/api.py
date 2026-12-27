"""``webui`` 的路由与校验层 —— 纯函数式的请求→响应，不碰 socket。

设计稿：``docs/design/DESIGN_webui.md`` §6、§8。

刻意与 ``http.server`` 解耦：``Api.handle()`` 收一组已经解好的请求要素、返回一个
``Response``，所以路由、校验、安全边界全部可以像普通函数那样测，不需要起端口、
不需要真浏览器。``server.py`` 只剩"把 socket 里的字节搬进来再搬出去"这一件事。

安全边界的三条：

  1. **只认回环 Host，且 Origin 必须同源**（挡 DNS rebinding：攻击者让自己域名
     解析到 127.0.0.1 后，浏览器发的 ``Host`` 会是那个域名）。
  2. **导入/导出不接受路径**：导出是 HTTP 下载（保存位置归浏览器管），导入收请求体
     里的 JSON 文本。这比"白名单目录内的文件名"更硬 —— 服务端根本没有"按请求给的路径
     读写"这条代码路径。唯一固定的写目标是"另存默认"那条既定路径。
  3. **请求体有上限**，二维码图片按 base64 收，落盘只写进自己建的临时目录。
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import queue
import re
import tempfile
import threading
from dataclasses import dataclass, field
from http import HTTPStatus
from urllib.parse import quote
from typing import Any, Callable

from webui.service import HISTORY_PAGE
from webui.session import ValidationError

MAX_BODY_BYTES = 8 * 1024 * 1024          # 8MB：够一张二维码截图，也够一份大配置
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_NAME_FORBIDDEN_RE = re.compile(r"""[\\/:*?"<>|\x00-\x1f]|^\.+""")
_JSON_SUFFIX = ".json"


@dataclass
class Response:
    status: int = HTTPStatus.OK
    body: bytes = b""
    content_type: str = "application/json; charset=utf-8"
    headers: dict[str, str] = field(default_factory=dict)

    @classmethod
    def json(cls, payload: Any, status: int = HTTPStatus.OK,
             **headers: str) -> "Response":
        return cls(status=status,
                   body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                   headers=headers)

    @classmethod
    def error(cls, status: int, message: str) -> "Response":
        return cls.json({"ok": False, "error": message}, status=status)

    @classmethod
    def text(cls, body: str, status: int = HTTPStatus.OK,
             content_type: str = "text/plain; charset=utf-8") -> "Response":
        return cls(status=status, body=body.encode("utf-8"),
                   content_type=content_type)


def host_is_loopback(host: str | None) -> bool:
    """``127.0.0.1:8760`` / ``localhost`` / ``[::1]:9000`` 都算，其余一律拒。"""
    if not host:
        return False
    name = host.strip().lower()
    if name.startswith("["):                      # IPv6 字面量：[::1] 或 [::1]:port
        end = name.find("]")
        if end < 0:
            return False
        return name[1:end] in LOOPBACK_HOSTS
    if name.count(":") == 1:                      # host:port
        name = name.split(":", 1)[0]
    return name in LOOPBACK_HOSTS


def origin_is_same_origin(origin: str | None, host: str | None) -> bool:
    """无 Origin（同导航请求）放行；有就必须与 Host 完全同 host:port。"""
    if not origin:
        return True
    match = re.match(r"^https?://([^/]+)$", origin.strip().lower())
    if not match:
        return False
    got = match.group(1)
    want = (host or "").strip().lower()
    if got == want:
        return True
    # 浏览器可能省略默认端口，也可能带端口；只补一次再比
    return f"{got}:80" == want or got == f"{want}:80"


def safe_download_name(name: Any) -> str:
    """把用户给的名字收成能当文件名用的样子：**消毒而不是拒绝**。

    这个名字只用于下载文件名与临时文件名，永远不参与"解析到哪个目录"的决定，
    所以没必要因为用户起了个中文名就 400；但分隔符、``..``、控制字符必须拿掉。
    """
    text = str(name or "").strip()
    text = _NAME_FORBIDDEN_RE.sub("_", text)
    text = text.replace("..", "_")
    text = text[:80].strip() or "weight_config"
    return text


def content_disposition(filename: str) -> str:
    """下载头。HTTP 头只允许 latin-1，中文文件名必须按 RFC 6266 编码。

    踩过的坑：直接 ``filename="我的配置.json"`` 会让 ``send_header`` 抛
    ``UnicodeEncodeError``，于是"用中文起名导出配置"这个最自然的动作直接 500。
    """
    ascii_name = re.sub(r"[^A-Za-z0-9._ -]", "_", filename).strip() or "weight_config.json"
    star = quote(filename, safe="")
    return f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{star}'


class Api:
    """路由表。新增命令只需要在这里加一行，``server.py`` 不用动。"""

    def __init__(
        self,
        session: Any,
        service: Any,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        request_shutdown: Callable[[], None] | None = None,
        broadcaster: "Broadcaster | None" = None,
    ) -> None:
        self.session = session
        self.service = service
        self.host = host
        self.port = port
        # SSE 心跳循环看这个标志收工。由 WebUIServer 在收尾时置位 —— 不能由
        # 请求线程自己去 shutdown()，那等于等自己退出。
        self.shutting_down = False
        self._request_shutdown = request_shutdown or (lambda: None)
        self.events = broadcaster or Broadcaster()
        session.attach_emitter(self.events.publish)   # 状态变化一律经广播出去

    # ------------------------------------------------------------ 入口

    def handle(
        self,
        method: str,
        path: str,
        *,
        host: str | None = None,
        origin: str | None = None,
        body: bytes = b"",
        query: dict[str, str] | None = None,
    ) -> Response:
        if not host_is_loopback(host or f"{self.host}:{self.port}"):
            return Response.error(HTTPStatus.FORBIDDEN, "只允许本机回环地址访问")
        if not origin_is_same_origin(origin, host or f"{self.host}:{self.port}"):
            return Response.error(HTTPStatus.FORBIDDEN, "跨站请求被拒绝")
        if len(body) > MAX_BODY_BYTES:
            return Response.error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "请求体过大")

        route = (method.upper(), path.rstrip("/") or "/")
        handler = self.ROUTES.get(route)
        if handler is None:
            return Response.error(HTTPStatus.NOT_FOUND, f"没有这个接口：{path}")
        try:
            return handler(self, body, query or {})
        except ValidationError as e:
            return Response.error(HTTPStatus.BAD_REQUEST, str(e))
        except Exception as e:  # 兜底：不把栈甩给前端，但要留一句能查的日志
            self.session.log(f"接口 {path} 失败: {type(e).__name__}: {e}", "FAIL")
            return Response.error(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                f"{type(e).__name__}: {e}")

    # ------------------------------------------------------------ 各路由

    def get_state(self, _body: bytes, _query: dict) -> Response:
        return Response.json({"ok": True, "state": self.session.snapshot()})

    def get_log(self, _body: bytes, query: dict) -> Response:
        """重连补齐用：前端 SSE 断了再连回来，按行号取一段。"""
        try:
            since = max(0, int(query.get("since", "0")))
        except ValueError:
            since = 0
        # v4.1：先在锁内取快照再过滤 —— 此前直接迭代 deque，worker 线程并发
        # append 会抛 "deque mutated during iteration"，被 handle 兜底翻成 500。
        with self.session._lock:
            rows = [r for r in self.session.log_lines if r["n"] > since]
        return Response.json({"ok": True, "lines": rows})

    def post_field(self, body: bytes, _query: dict) -> Response:
        payload = self._json_body(body)
        name = str(payload.get("name", ""))
        self.session.set_field(name, payload.get("value"))
        return Response.json({"ok": True, "state": self.session.snapshot()})

    def post_detect(self, _body: bytes, _query: dict) -> Response:
        self.service.detect_questions()
        return Response.json({"ok": True, "state": self.session.snapshot()})

    def post_qr(self, body: bytes, _query: dict) -> Response:
        """二维码按 base64 收，写进自己建的临时目录后交给 service 解码。"""
        payload = self._json_body(body)
        raw = str(payload.get("image_base64", ""))
        if "," in raw[:64]:                     # 容忍 data:image/png;base64, 前缀
            raw = raw.split(",", 1)[1]
        try:
            blob = base64.b64decode(raw, validate=True)
        except (binascii.Error, ValueError):
            raise ValidationError("二维码图片不是合法的 base64") from None
        if not blob:
            raise ValidationError("二维码图片是空的")
        suffix = str(payload.get("filename", ""))
        ext = os.path.splitext(suffix)[1].lower()
        if ext not in {".png", ".jpg", ".jpeg", ".bmp", ".gif"}:
            ext = ".png"
        tmp_dir = tempfile.mkdtemp(prefix="wjx_qr_")
        path = os.path.join(tmp_dir, f"qr{ext}")
        try:
            with open(path, "wb") as fh:
                fh.write(blob)
            self.service.import_qr(path)
        finally:
            try:
                os.remove(path)
                os.rmdir(tmp_dir)
            except OSError:
                pass
        return Response.json({"ok": True, "state": self.session.snapshot()})

    def post_config_import(self, body: bytes, _query: dict) -> Response:
        """导入收 JSON 文本本身，不收路径 —— 服务端没有"按请求读写文件"这条路。"""
        payload = self._json_body(body)
        text = payload.get("content")
        if not isinstance(text, str) or not text.strip():
            raise ValidationError("配置内容为空")
        name = safe_download_name(payload.get("name", "上传的配置"))
        tmp_dir = tempfile.mkdtemp(prefix="wjx_cfg_")
        path = os.path.join(tmp_dir, f"{name}{_JSON_SUFFIX}")
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
            if payload.get("clear") is True:
                self.service.import_config(path, allow_clear=True)
            else:
                self.service.import_config(path)
        finally:
            try:
                os.remove(path)
                os.rmdir(tmp_dir)
            except OSError:
                pass
        return Response.json({"ok": True, "state": self.session.snapshot()})

    def post_config_export(self, body: bytes, _query: dict) -> Response:
        """导出=当场把配置序列化给浏览器下载，不在服务器上留副本。"""
        payload = self._json_body(body)
        name = safe_download_name(payload.get("name", "weight_config"))
        cfg = self.service.current_config_for_export()
        if cfg is None:
            raise ValidationError("当前没有可导出的权重配置（请先探测题目）")
        from src.config_io import config_document
        doc = json.dumps(config_document(cfg, {
            "name": name, "survey_url": self.session.url[:200],
        }), ensure_ascii=False, indent=2)
        quoted = f"{name}{_JSON_SUFFIX}"
        return Response(
            status=HTTPStatus.OK,
            body=doc.encode("utf-8"),
            content_type="application/json; charset=utf-8",
            headers={"Content-Disposition": content_disposition(quoted)},
        )

    def post_save_default(self, _body: bytes, _query: dict) -> Response:
        self.service.save_default_config()
        return Response.json({"ok": True, "state": self.session.snapshot()})

    # ------------------------------------------------------------ 历史记录

    def get_history_runs(self, _body: bytes, query: dict) -> Response:
        """批次列表 + 全库统计，一次给全：界面那张表两样都要。"""
        try:
            limit = int(query.get("limit", "50"))
        except ValueError:
            limit = 50
        return Response.json({
            "ok": True,
            "runs": self.service.history_runs(limit),
            "stats": self.service.history_stats(),
        })

    def get_history_answers(self, _body: bytes, query: dict) -> Response:
        try:
            run_id = int(query.get("run_id", "0"))
        except ValueError:
            run_id = 0
        return Response.json({"ok": True, "run_id": run_id,
                              "summary": (self.service.history_summary(run_id)
                                          if hasattr(self.service, "history_summary") else {}),
                              "answers": (self.service.history_answers(run_id, success_only=True)
                                          if query.get("success_only") == "1"
                                          else self.service.history_answers(run_id))})

    def get_history_export(self, _body: bytes, query: dict) -> Response:
        """下载而不是"服务器上的某个路径"：与配置导出同一条安全边界（设计稿 §6）。"""
        filters: dict[str, Any] = {}
        if "run_id" in query:
            try:
                filters["run_id"] = int(query["run_id"])
            except ValueError as e:
                raise ValidationError("批次号无效") from e
        if query.get("success_only") == "1":
            filters["success_only"] = True
        name, data = self.service.history_export(query.get("kind", ""), **filters)
        return Response(
            status=HTTPStatus.OK,
            body=data,
            content_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": content_disposition(name)},
        )

    def post_replay_review(self, body: bytes, _query: dict) -> Response:
        payload = self._json_body(body)
        keys = ("run_id", "attempt", "source_row")
        if any(type(payload.get(k)) is not int or not 0 < payload[k] < 2**63 for k in keys):
            raise ValidationError("批次、尝试和数据行需为正整数")
        if payload.get("confirmed") is not True or payload.get("decision") not in ("success", "failed"):
            raise ValidationError("请明确核对接收记录后确认")
        self.service.review_replay(payload["run_id"], payload["attempt"],
                                   payload["source_row"], payload["decision"])
        return Response.json({"ok": True})

    def post_history_purge(self, body: bytes, _query: dict) -> Response:
        """两步删除：不带 token 只拿到"会删几条 + 一次性凭据"，带回来才真删。

        请求里没有"删多少 / 删哪几天"这类参数 —— 范围由服务端定，客户端只能选择
        确认或取消，篡改请求体换不掉删除范围。
        """
        payload = self._json_body(body)
        token = payload.get("token")
        if not token:
            return Response.json({"ok": True, **self.service.purge_preview()})
        removed = self.service.purge_confirm(str(token))
        return Response.json({"ok": True, "removed": removed,
                              "state": self.session.snapshot()})

    def post_confirm(self, body: bytes, _query: dict) -> Response:
        """浏览器把确认的答案交回来。

        id 不认识就是 400 而不是静默成功：那条确认多半已经超时作废，而"答了但没生效"
        与"答了且生效"在用户看来完全一样 —— 只有批次从第 1 份开跑之后才会露馅。
        """
        payload = self._json_body(body)
        cid = payload.get("id")
        if not cid:
            raise ValidationError("缺少确认 id")
        if not self.session.confirms.answer(cid, payload.get("accept", False)):
            raise ValidationError("这个确认已经过期或答过了")
        return Response.json({"ok": True, "state": self.session.snapshot()})

    def post_history_refresh(self, _body: bytes, _query: dict) -> Response:
        """换视图之后想拿最新批次：只回历史负载，不夹带整份 state。

        没有这个端点的话前端只能退回去打 ``/api/state`` —— 那个响应带着整张
        权重表，而它和"刚跑完的那几批"没有半点关系，白给浏览器传几十 KB。
        """
        return Response.json({"ok": True,
                              "runs": self.service.history_runs(HISTORY_PAGE),
                              "stats": self.service.history_stats()})

    def post_weights(self, body: bytes, _query: dict) -> Response:
        """把权重表第 4 列写回会话。解析发生在点开始/导出时，不在这里。"""
        payload = self._json_body(body)
        texts = payload.get("texts")
        if not isinstance(texts, dict):
            raise ValidationError("texts 必须是一个 题号→字符串 的对象")
        try:
            cleaned = {int(k): ("" if v is None else str(v))
                       for k, v in texts.items()}
        except (TypeError, ValueError):
            raise ValidationError("题号必须是整数") from None
        for i in cleaned:
            self.session.sources[i] = "手动编辑"
        self.session.set_weight_texts(cleaned)
        return Response.json({"ok": True, "state": self.session.snapshot()})

    def post_run(self, _body: bytes, _query: dict) -> Response:
        self.service.start_run()
        return Response.json({"ok": True, "state": self.session.snapshot()})

    def post_stop(self, _body: bytes, _query: dict) -> Response:
        self.service.request_stop()
        return Response.json({"ok": True, "state": self.session.snapshot()})

    def post_shutdown(self, _body: bytes, _query: dict) -> Response:
        self._request_shutdown()
        return Response.json({"ok": True, "stopping": True})

    def get_health(self, _body: bytes, _query: dict) -> Response:
        return Response.text("ok", content_type="text/plain; charset=utf-8")

    # ------------------------------------------------------------ 内部

    @staticmethod
    def _json_body(body: bytes) -> dict[str, Any]:
        if not body:
            return {}
        try:
            parsed = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValidationError("请求体不是合法的 JSON") from None
        if not isinstance(parsed, dict):
            raise ValidationError("请求体必须是一个 JSON 对象")
        return parsed

    ROUTES: dict[tuple[str, str], Callable[..., Response]] = {
        ("GET", "/api/state"): get_state,
        ("GET", "/api/log"): get_log,
        ("GET", "/api/health"): get_health,
        ("POST", "/api/field"): post_field,
        ("POST", "/api/detect"): post_detect,
        ("POST", "/api/qr"): post_qr,
        ("POST", "/api/config/import"): post_config_import,
        ("POST", "/api/config/export"): post_config_export,
        ("POST", "/api/config/save-default"): post_save_default,
        ("POST", "/api/weights"): post_weights,
        ("GET", "/api/history/runs"): get_history_runs,
        ("GET", "/api/history/answers"): get_history_answers,
        ("GET", "/api/history/export"): get_history_export,
        ("POST", "/api/history/review"): post_replay_review,
        ("POST", "/api/history/purge"): post_history_purge,
        ("POST", "/api/history/refresh"): post_history_refresh,
        ("POST", "/api/confirm"): post_confirm,
        ("POST", "/api/run"): post_run,
        ("POST", "/api/stop"): post_stop,
        ("POST", "/api/shutdown"): post_shutdown,
    }


class Broadcaster:
    """SSE 扇出：每个客户端一条有界队列，慢客户端丢最旧而不是拖死别人。

    丢了消息不是灾难 —— 队列里塞一个 ``gap`` 标记，前端收到就重取一次
    ``/api/state``，语义上仍然收敛到最新状态。
    """

    def __init__(self, capacity: int = 500) -> None:
        self.capacity = capacity
        self._subs: list[queue.Queue] = []
        # 订阅/退订/计数与 publish 跑在不同线程里（worker 广播、HTTP 线程进出），
        # check-then-act（先查 client_count 再 subscribe）在两次调用之间不成立。
        self._lock = threading.Lock()

    def subscribe(self) -> queue.Queue:
        sub: queue.Queue = queue.Queue(maxsize=self.capacity)
        with self._lock:
            self._subs.append(sub)
        return sub

    def subscribe_capped(self, max_clients: int) -> queue.Queue | None:
        """原子地「没满才订阅」：满了返回 ``None``。

        检查与登记必须在同一次加锁里完成 —— 拆成"先查 ``client_count`` 再
        ``subscribe``"两步时，两个页面同时刷新可以双双过检，上限短暂超 1~2 个。
        """
        sub: queue.Queue = queue.Queue(maxsize=self.capacity)
        with self._lock:
            if len(self._subs) >= max_clients:
                return None
            self._subs.append(sub)
        return sub

    def unsubscribe(self, sub: queue.Queue) -> None:
        with self._lock:
            try:
                self._subs.remove(sub)
            except ValueError:
                pass

    def publish(self, kind: str, payload: Any) -> None:
        item = (kind, payload)
        with self._lock:
            subs = list(self._subs)
        for sub in subs:
            try:
                sub.put_nowait(item)
            except queue.Full:
                # 慢客户端不该拖死别人：把积压整段丢掉，留一个 gap 让它去重取快照，
                # 再把最新这条送出去。语义上仍然收敛到"当前状态"。
                dropped = 0
                while True:
                    try:
                        sub.get_nowait()
                    except queue.Empty:
                        break
                    dropped += 1
                try:
                    sub.put_nowait(("gap", {"dropped": dropped}))
                    sub.put_nowait(item)
                except queue.Full:            # pragma: no cover - 竞争窗口
                    pass

    @property
    def client_count(self) -> int:
        with self._lock:
            return len(self._subs)
