"""
API Key 存储
只保存密钥的 SHA-256 摘要，明文仅在创建时返回一次
"""

import hashlib
import json
import os
import secrets
import threading
import time
from pathlib import Path


KEY_PREFIX = "bs_"
PUBLIC_FIELDS = (
    "id", "name", "prefix", "enabled", "created_at",
    "expires_at", "last_used_at", "last_used_ip",
)


def _digest(api_key: str) -> str:
    # 密钥是 256 位随机数，无法穷举，不需要 PBKDF2 这类慢哈希
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


def _check_name(name) -> str:
    name = name.strip() if isinstance(name, str) else ""
    if not name or len(name) > 50 or not name.isprintable():
        raise ValueError("name 必须是 1~50 个字符，且不能包含换行等控制字符")
    return name


def _check_expires_at(expires_at):
    if expires_at is None:
        return None
    if isinstance(expires_at, bool) or not isinstance(expires_at, (int, float)):
        raise ValueError("expires_at 必须是秒级 Unix 时间戳，或 null 表示永不过期")
    if not time.time() < expires_at < 1e11:
        raise ValueError("expires_at 必须是将来的秒级 Unix 时间戳")
    return int(expires_at)


class ApiKeyStore:
    """API Key 的增删改查与校验，Waitress 多线程共用"""

    SAVE_USAGE_INTERVAL = 60  # 每个 Key 的使用时间最多每分钟落盘一次

    def __init__(self, path: Path, logger):
        self.path = Path(path)
        self.logger = logger
        self._lock = threading.Lock()
        self._usage_saved_at = {}  # key_id -> 上次落盘时间
        self._unreadable = False
        self._records = self._load()

    def _load(self) -> list:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                records = json.load(f)["keys"]
            if not all(isinstance(r["hash"], str) and set(PUBLIC_FIELDS) <= r.keys() for r in records):
                raise ValueError("字段缺失")
            return records
        except FileNotFoundError:
            return []
        except OSError as e:
            # 文件可能完好（如权限不对），原样保留，并禁止写入以免覆盖
            self._unreadable = True
            self.logger.web.error(f"读取 API Key 文件失败，修复并重启前所有 Key 不可用: {e}")
            return []
        except Exception as e:
            backup = self.path.with_name(f"{self.path.name}.old.{int(time.time())}")
            self.logger.web.error(f"加载 API Key 失败，现有 Key 全部失效，原文件移到 {backup}: {e}")
            try:
                os.replace(self.path, backup)
            except OSError as move_error:
                self.logger.web.error(f"移动损坏的 API Key 文件失败: {move_error}")
            return []

    def _save(self, records: list):
        if self._unreadable:
            raise OSError(f"{self.path} 启动时读取失败，请修复后重启")
        tmp = self.path.with_name(self.path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"keys": records}, f, indent=2, ensure_ascii=False)
        os.replace(tmp, self.path)

    def _commit(self, records: list):
        """先落盘再换掉内存，写盘失败时两边都保持原样"""
        self._save(records)
        self._records = records

    @staticmethod
    def _public(record: dict) -> dict:
        return {field: record[field] for field in PUBLIC_FIELDS}

    def list_keys(self) -> list:
        with self._lock:
            return [self._public(r) for r in self._records]

    def create(self, name, expires_at=None) -> tuple[str, dict]:
        """创建 Key，返回 (明文, 公开信息)"""
        api_key = KEY_PREFIX + secrets.token_urlsafe(32)
        record = {
            "id": secrets.token_hex(8),
            "name": _check_name(name),
            "prefix": api_key[:9],
            "hash": _digest(api_key),
            "enabled": True,
            "created_at": int(time.time()),
            "expires_at": _check_expires_at(expires_at),
            "last_used_at": None,
            "last_used_ip": None,
        }
        with self._lock:
            self._commit(self._records + [record])
        return api_key, self._public(record)

    def update(self, key_id: str, changes: dict) -> dict | None:
        """修改名称、启用状态或过期时间，Key 不存在时返回 None"""
        checked = {}
        if "name" in changes:
            checked["name"] = _check_name(changes["name"])
        if "enabled" in changes:
            if not isinstance(changes["enabled"], bool):
                raise ValueError("enabled 必须是布尔值")
            checked["enabled"] = changes["enabled"]
        if "expires_at" in changes:
            checked["expires_at"] = _check_expires_at(changes["expires_at"])
        if not checked:
            raise ValueError("没有可更新的字段，支持 name、enabled、expires_at")

        with self._lock:
            for i, record in enumerate(self._records):
                if record["id"] == key_id:
                    updated = {**record, **checked}
                    self._commit(self._records[:i] + [updated] + self._records[i + 1:])
                    return self._public(updated)
        return None

    def delete(self, key_id: str) -> dict | None:
        """删除 Key 并返回其公开信息，不存在时返回 None"""
        with self._lock:
            for i, record in enumerate(self._records):
                if record["id"] == key_id:
                    self._commit(self._records[:i] + self._records[i + 1:])
                    return self._public(record)
        return None

    def verify(self, api_key: str, client_ip: str) -> dict | None:
        """校验明文 Key，有效时记录使用时间并返回公开信息"""
        digest = _digest(api_key)
        now = time.time()
        with self._lock:
            record = next((r for r in self._records if r["hash"] == digest), None)
            if record is None or not record["enabled"]:
                return None
            if record["expires_at"] is not None and record["expires_at"] <= now:
                return None

            record["last_used_at"] = int(now)
            record["last_used_ip"] = client_ip
            if now - self._usage_saved_at.get(record["id"], 0) >= self.SAVE_USAGE_INTERVAL:
                self._usage_saved_at[record["id"]] = now
                try:
                    self._save(self._records)
                except OSError as e:
                    self.logger.web.warning(f"保存 API Key 使用时间失败: {e}")
            return self._public(record)
