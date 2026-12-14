"""One-image official API requests with durable deduplication and no automatic retries."""

import base64
import hashlib
import io
import json
import re
import sqlite3
import time
import urllib.request
from contextlib import closing
from datetime import datetime
from pathlib import Path

import httpx
from PIL import Image


def read_reference(path):
    """Validate bounded image bytes before they reach a paid request.

    Args:
        path: A file resolved from a real message attachment or saved anchor.

    Returns:
        Original image bytes and a supported MIME type.
    """
    path = Path(path)
    if not 0 < path.stat().st_size <= 20 * 1024 * 1024:
        raise ValueError("reference_size")
    data = path.read_bytes()
    with Image.open(io.BytesIO(data)) as image:
        mime = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}.get(
            image.format
        )
        if not mime or image.width * image.height > 40_000_000:
            raise ValueError("reference_format")
        image.verify()
    return data, mime


def explicit_image_request(text):
    """Check the actual user input before permitting a paid generation.

    Args:
        text: Current actual private user message.

    Returns:
        Whether it contains an explicit image request rather than just discussion.
    """
    text = re.sub(r"(?:不(?:用|要)|别用)(?:使用)?(?:参考图|锚定图|参考|锚定)", "", text)
    if re.search(
        r"不要.*(?:画|图)|别.*画|不许.*画|不需要.*(?:画|图)|先不.*(?:画|图)|不画|不让.*画",
        text,
    ):
        return False
    if re.search(
        r"(?:^|[，,。！!；;\s])(?:那|好|现在|继续|请)?[，,\s]*(?:你|宝宝|你)?[，,\s]*(?:来)?画(?:吧|呀|啊|啦|给我看|给你看)?[。！!~～\s]*$",
        text,
    ):
        return True
    if re.search(
        "^(?:" + "|".join(__import__("identity_who").self_names() + ["你"]) + ")?(?:会不会|会|能否).*?(?:画画|生图).*?(?:吗|么|[?？])", text
    ):
        return False
    # 只是讨论工具/能力，不是让你现在画
    if re.search(r"画图工具|生图工具|工具没装|没装好|装没装|能不能画|可以画吗", text):
        if not re.search(r"(?:那|就)?(?:你)?(?:现在|这轮)?画(?:吧|呀|啊)", text):
            return False
    # 「想看你画…」「看你画…」也是明确请求
    if re.search(r"(?:想看|看)你(?:来)?画|你(?:来)?画(?:一下|一张|个|幅)", text):
        return True
    return bool(
        re.search(
            r"画(?:一|个|张|幅|下|图|画|出|点|穿|戴|坐|站|躺|抱|亲|笑|跑|睡)"
            r"|(?:帮我|给我|开始|我要)生图|生成.*(?:图|照片)|来(?:一)?张|自拍|绘制"
            r"|帮我.*(?:画|图)|(?:draw|generate|create).*(?:image|picture|photo)",
            text,
            re.IGNORECASE,
        )
    )


class ImageIntent:
    """Bind short approval phrases to recent actual image-related user messages."""

    def __init__(self):
        self.sessions = {}

    def observe(self, scope, message_id, text, now):
        """Track a private user turn without retaining its full content.

        Args:
            scope: Actual platform conversation identity.
            message_id: Actual current user message ID.
            text: Actual current user text.
            now: Monotonic time of receipt.
        """
        if not scope or not message_id:
            return
        self.sessions = {
            key: value
            for key, value in self.sessions.items()
            if now - value["started"] <= 300
        }
        previous = self.sessions.get(scope)
        if previous and previous["message_id"] == message_id:
            return
        if re.search(
            r"不要.*(?:画|图)|别.*(?:画|试)|不许.*画|先不.*(?:画|试)|不画|不让.*画|取消",
            text,
        ):
            self.sessions.pop(scope, None)
            return
        followup = bool(
            re.fullmatch(
                r"\s*(?:那|好|嗯)?[，,\s]*(?:你)?(?:再)?(?:试试|试一下|试一次|来一张|开始吧)[吧呀啊。！!~～\s]*",
                text,
            )
        )
        direct = explicit_image_request(text)
        topical = bool(
            re.search(r"生图|画图|画画|提示词|参考图|锚定图|画一张|画自己", text)
        )
        allowed = direct or bool(followup and previous)
        if direct or topical or (followup and previous):
            self.sessions[scope] = {
                "message_id": message_id,
                "started": previous["started"] if followup and previous else now,
                "allowed": allowed,
            }
        else:
            self.sessions.pop(scope, None)

    def allows(self, scope, message_id, now):
        """Check one bound follow-up without refreshing its authorization lifetime.

        Args:
            scope: Actual platform conversation identity.
            message_id: Actual current user message ID.
            now: Current monotonic time.

        Returns:
            Whether this exact turn is authorized by the recent discussion.
        """
        value = self.sessions.get(scope)
        return bool(
            value
            and value["message_id"] == message_id
            and value["allowed"]
            and now - value["started"] <= 300
        )


class ImageService:
    """Keep image credentials and artifacts outside memory/persona data."""

    def __init__(self, root, key_file, model="gpt-image-2.5-flare", daily_limit=10):
        self.root = Path(root)
        self.key_file = Path(key_file)
        self.model = model
        self.daily_limit = max(0, int(daily_limit))
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = self.root / "requests.db"
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute(
                "CREATE TABLE IF NOT EXISTS jobs (request_key TEXT PRIMARY KEY, day TEXT NOT NULL, state TEXT NOT NULL, prompt_hash TEXT NOT NULL, model TEXT NOT NULL, path TEXT, usage TEXT, error TEXT)"
            )
            if "delivery" not in {
                row[1] for row in c.execute("PRAGMA table_info(jobs)")
            }:
                c.execute("ALTER TABLE jobs ADD COLUMN delivery TEXT")
            if "references_json" not in {
                row[1] for row in c.execute("PRAGMA table_info(jobs)")
            }:
                c.execute("ALTER TABLE jobs ADD COLUMN references_json TEXT")
            for column in ("generated_by", "character_id", "owner", "prompt_text"):
                if column not in {
                    row[1] for row in c.execute("PRAGMA table_info(jobs)")
                }:
                    c.execute(f"ALTER TABLE jobs ADD COLUMN {column} TEXT")

    def last_generated(self, scope_prefix: str = ""):
        """Resolve the latest delivered local output without another API call.

        Returns:
            Verified image path and original generation request identity.

        Raises:
            ValueError: No recent successfully delivered private image is available.
        """
        # 以前这里写死了某个 QQ 号，别人装上去永远取不到自己的图。
        # 现在按调用方给的前缀取；没给就不加过滤（取最近一张成功的）。
        sql = (
            "SELECT path,request_key FROM jobs WHERE state='generated' "
            "AND delivery='adapter_accepted'"
        )
        args = ()
        prefix = str(scope_prefix or "").strip()
        if prefix:
            sql += " AND request_key LIKE ?"
            args = (prefix + "%",)
        sql += " ORDER BY rowid DESC LIMIT 1"
        with closing(sqlite3.connect(self.db)) as c:
            row = c.execute(sql, args).fetchone()
        if not row:
            raise ValueError("no_generated_image")
        path = Path(row[0]).resolve()
        if (
            path.parent != self.root.resolve()
            or not 0 <= time.time() - path.stat().st_mtime <= 1800
        ):
            raise ValueError("generated_image_not_recent")
        read_reference(path)
        return path, row[1]

    def claim_send(self, request_key):
        """Claim one generated artifact for one delivery attempt.

        Args:
            request_key: Stable original request identity.

        Returns:
            Whether this is the first delivery attempt; crash outcomes never resend.
        """
        with closing(sqlite3.connect(self.db)) as c, c:
            return (
                c.execute(
                    "UPDATE jobs SET delivery='unknown' WHERE request_key=? AND state='generated' AND delivery IS NULL",
                    (request_key,),
                ).rowcount
                == 1
            )

    def finish_send(self, request_key):
        """Record adapter acceptance, which is not proof the user saw the image.

        Args:
            request_key: Actual claimed request identity.
        """
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute(
                "UPDATE jobs SET delivery='adapter_accepted' WHERE request_key=? AND delivery='unknown'",
                (request_key,),
            )

    def _post(self, url, **kwargs):
        """Use the configured Windows proxy even when only NO_PROXY is inherited.

        Args:
            url: Official image endpoint.
            **kwargs: Request headers, payload and timeout.

        Returns:
            The HTTP response without automatic retries.
        """
        proxies = urllib.request.getproxies()
        proxy = proxies.get("https") or proxies.get("all")
        if not proxy and hasattr(urllib.request, "getproxies_registry"):
            registry = urllib.request.getproxies_registry()
            proxy = registry.get("https") or registry.get("all")
        with httpx.Client(proxy=proxy, trust_env=False) as client:
            return client.post(url, **kwargs)

    def generate(
        self, request_key, prompt, post=None, references=None, character_id=None
    ):
        """Generate once; uncertain issued requests remain blocked from replay.

        Args:
            request_key: Actual source identity, independent of model prompt rewrites.
            prompt: Model-composed image description.
            post: Optional local transport double.
            references: Actual local reference attachments, never model-supplied paths.
            character_id: ``xiaop`` for a self-portrait; never guessed from image bytes.

        Returns:
            Safe status and a generated local artifact when available.
        """
        if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 8000:
            return {"state": "invalid_prompt"}
        reference_files = []
        reference_hashes = []
        if references:
            if len(references) > 3:
                return {"state": "invalid_reference"}
            try:
                for index, reference in enumerate(references):
                    data, mime = read_reference(reference)
                    suffix = {
                        "image/png": "png",
                        "image/jpeg": "jpg",
                        "image/webp": "webp",
                    }[mime]
                    reference_files.append(
                        ("image[]", (f"reference_{index}.{suffix}", data, mime))
                    )
                    reference_hashes.append(hashlib.sha256(data).hexdigest())
            except (OSError, ValueError, Image.DecompressionBombError):
                return {"state": "invalid_reference"}
        secret = ""
        for line in self.key_file.read_text(encoding="utf-8-sig").splitlines():
            if line.startswith("OPENAI_API_KEY="):
                secret = line.split("=", 1)[1].strip().strip("\"'")
        if not secret:
            return {"state": "missing_key"}
        day = datetime.now().astimezone().date().isoformat()
        with closing(sqlite3.connect(self.db, timeout=10)) as c, c:
            c.row_factory = sqlite3.Row
            c.execute("BEGIN IMMEDIATE")
            old = c.execute(
                "SELECT * FROM jobs WHERE request_key=?", (request_key,)
            ).fetchone()
            if old:
                return {"state": old["state"], "path": old["path"], "cached": True}
            if (
                c.execute("SELECT count(*) FROM jobs WHERE day=?", (day,)).fetchone()[0]
                >= self.daily_limit
            ):
                return {"state": "daily_limit"}
            c.execute(
                "INSERT INTO jobs(request_key,day,state,prompt_hash,model) VALUES(?,?,'unknown',?,?)",
                (
                    request_key,
                    day,
                    hashlib.sha256(prompt.encode()).hexdigest(),
                    self.model,
                ),
            )
            c.execute(
                "UPDATE jobs SET references_json=?, prompt_text=? WHERE request_key=?",
                (json.dumps(reference_hashes), str(prompt)[:400], request_key),
            )
        state, path, usage, error = "unknown", None, None, None
        try:
            payload = {
                "model": self.model,
                "prompt": prompt,
                "n": 1,
                "size": "1024x1024",
                "quality": "medium",
                "output_format": "png",
            }
            # 有参考图时要求保真：不加这句，模型会把脸重画成别人
            if reference_files:
                payload["input_fidelity"] = "high"
            kwargs = (
                {
                    "files": reference_files,
                    "data": {k: str(v) for k, v in payload.items()},
                }
                if reference_files
                else {"json": payload}
            )
            # 连不上（超时/连接失败）自动重试两次：这种失败请求没成立，重试不会重复扣费。
            # 4xx/5xx 不重试——那可能已经算过一次。
            import time as _time

            _url = "https://api.openai.com/v1/images/" + (
                "edits" if reference_files else "generations"
            )
            _headers = {"Authorization": "Bearer " + secret}
            _last_exc = None
            response = None
            for _attempt in range(3):
                try:
                    response = (post or self._post)(
                        _url, headers=_headers, **kwargs, timeout=240
                    )
                    break
                except Exception as _exc:  # noqa: BLE001
                    _last_exc = _exc
                    _name = type(_exc).__name__
                    if _name in (
                        "ConnectTimeout",
                        "ConnectError",
                        "ReadTimeout",
                        "RemoteProtocolError",
                    ):
                        if _attempt < 2:
                            _time.sleep(2 * (_attempt + 1))
                            continue
                    raise
            if response is None and _last_exc is not None:
                raise _last_exc
            if response.status_code == 400 and reference_files and "input_fidelity" in payload:
                # 这个模型不认这个参数：去掉再来一次
                payload.pop("input_fidelity", None)
                kwargs = {
                    "files": reference_files,
                    "data": {k: str(v) for k, v in payload.items()},
                }
                response = (post or self._post)(
                    _url, headers=_headers, **kwargs, timeout=240
                )
            if response.status_code != 200:
                state = "rejected" if 400 <= response.status_code < 500 else "unknown"
                error = "http_" + str(response.status_code)
                # 只记状态码等于什么都不知道；把服务端原话带上
                try:
                    _detail = response.json().get("error", {})
                    _msg = str(_detail.get("message") or "")[:160]
                    _code = str(_detail.get("code") or "")
                    if _code:
                        error += ":" + _code
                    if _msg:
                        error += " " + _msg
                except (ValueError, AttributeError, TypeError):
                    try:
                        error += " " + str(response.text or "")[:200]
                    except Exception:
                        pass
                else:
                    # 有 JSON 但 message 为空：照样把原始返回带上，不然查不出 403 的原因
                    if " " not in error:
                        try:
                            error += " " + str(response.text or "")[:200]
                        except Exception:
                            pass
                try:
                    code = response.json().get("error", {}).get("code")
                    if code in (
                        "credit_balance_exhausted",
                        "insufficient_quota",
                        "billing_hard_limit_reached",
                        "organization_verification_required",
                        "model_not_found",
                        "invalid_api_key",
                    ):
                        error = code
                except (ValueError, AttributeError, TypeError):
                    pass
            else:
                body = response.json()
                usage = body.get("usage")
                image = base64.b64decode(body["data"][0]["b64_json"], validate=True)
                if (
                    not image.startswith(b"\x89PNG\r\n\x1a\n")
                    or len(image) > 32 * 1024 * 1024
                ):
                    raise ValueError("invalid_image")
                target = self.root / (
                    hashlib.sha256(request_key.encode()).hexdigest() + ".png"
                )
                target.write_bytes(image)
                path, state = str(target), "generated"
        except Exception as exc:  # noqa: BLE001 - Preserve uncertain requests without leaking secrets.
            # Never log exception bodies, credentials, response data or user prompts.
            error = type(exc).__name__
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute(
                "UPDATE jobs SET state=?,path=?,usage=?,error=?,generated_by='xiaop',character_id=COALESCE(?,character_id) WHERE request_key=?",
                (
                    state,
                    path,
                    json.dumps(usage) if usage is not None else None,
                    error,
                    character_id,
                    request_key,
                ),
            )
        return {
            "state": state,
            "path": path,
            "error": error,
            "usage": usage,
            "cached": False,
        }
