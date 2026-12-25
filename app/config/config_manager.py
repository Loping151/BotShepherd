"""
配置管理器
负责管理所有配置文件的读写和验证
"""

import json
import os
import shutil
import asyncio
import signal
import threading
from pathlib import Path
from typing import Dict, List, Any, Optional, Set
from datetime import datetime, timedelta, timezone

from .config_validator import ConfigValidator, ConfigTemplate

class ConfigManager:
    """配置管理器"""

    def __init__(self):
        self.config_dir = Path("config")
        self.connections_dir = self.config_dir / "connections"
        self.account_dir = self.config_dir / "account"
        self.group_dir = self.config_dir / "group"

        # 配置缓存
        self._global_config = None
        self._global_config_lock = threading.RLock()
        self._connections_config = {}
        self._account_configs = {}
        self._group_configs = {}

        # 脏数据标记（只标记accounts和groups）
        self._dirty_accounts: Set[str] = set()
        self._dirty_groups: Set[str] = set()

        # 定时保存任务
        self._auto_save_task = None
        self._is_running = False

        # 配置文件监控
        self._config_watcher = None
        # self._config_backup = None

        # 配置验证器
        self._validator = ConfigValidator()
        
    def set_logger(self, logger):
        self.logger = logger
        
    def log(self, message, level="info"):
        if hasattr(self, 'logger') and self.logger:
            if level == "info":
                self.logger.info(message)
            elif level == "warning":
                self.logger.warning(message)
            elif level == "error":
                self.logger.error(message)
        else:
            if level == "info":
                print(message)
            elif level == "warning":
                print(f"WARNING: {message}")
            elif level == "error":
                print(f"ERROR: {message}")

    def _backup_corrupted_config(self, config_file: Path) -> bool:
        try:
            backup_file = config_file.with_suffix('.json.old')

            if backup_file.exists():
                timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
                backup_file = config_file.with_suffix(f'.json.old.{timestamp}')

            shutil.copy2(config_file, backup_file)
            self.log(f"已备份损坏的配置文件: {config_file} -> {backup_file}", "warning")
            return True
        except Exception as e:
            self.log(f"备份配置文件失败 {config_file}: {e}", "error")
            return False

    async def initialize(self):
        """初始化配置管理器"""
        # 创建配置目录
        self._ensure_directories()

        # 加载所有配置
        await self._load_all_configs()

        # 启动定时保存任务
        self._is_running = True
        self._start_auto_save_task()
    
    def _ensure_directories(self):
        """确保配置目录存在"""
        self.config_dir.mkdir(exist_ok=True)
        self.connections_dir.mkdir(exist_ok=True)
        self.account_dir.mkdir(exist_ok=True)
        self.group_dir.mkdir(exist_ok=True)
    
    async def _load_all_configs(self):
        """加载所有配置文件"""
        # 加载全局配置
        await self._load_global_config()
        
        # 加载连接配置
        await self._load_connections_config()
        
        # 加载账号配置
        await self._load_account_configs()
        
        # 加载群组配置
        await self._load_group_configs()
    
    async def _load_global_config(self):
        """加载全局配置"""
        global_config_file = self.config_dir / "global_config.json"

        if global_config_file.exists():
            try:
                with open(global_config_file, 'r', encoding='utf-8') as f:
                    self._global_config = json.load(f)
            except Exception as e:
                self.log(f"加载全局配置失败: {e}", "warning")
                # 备份损坏的配置文件
                self._backup_corrupted_config(global_config_file)
                # 按新建配置流程处理
                self._global_config = ConfigTemplate.get_default_global_config()
                await self._save_global_config()
        else:
            self._global_config = ConfigTemplate.get_default_global_config()
            await self._save_global_config()
    
    async def _load_connections_config(self):
        """加载连接配置"""
        self._connections_config = {}

        if not self.connections_dir.exists():
            return

        for config_file in self.connections_dir.glob("*.json"):
            try:
                with open(config_file, 'r', encoding='utf-8') as f:
                    config = json.load(f)
                    connection_id = config_file.stem
                    self._connections_config[connection_id] = config
            except Exception as e:
                self.log(f"加载连接配置失败 {config_file}: {e}", "warning")
                # 备份损坏的配置文件
                self._backup_corrupted_config(config_file)
    
    async def _load_account_configs(self):
        """加载账号配置"""
        self._account_configs = {}

        if not self.account_dir.exists():
            return

        for config_file in self.account_dir.glob("*.json"):
            try:
                with open(config_file, 'r', encoding='utf-8') as f:
                    config = json.load(f)
                    account_id = config_file.stem
                    self._account_configs[account_id] = config
            except Exception as e:
                self.log(f"加载账号配置失败 {config_file}: {e}", "warning")
                # 备份损坏的配置文件
                self._backup_corrupted_config(config_file)

    async def _load_group_configs(self):
        """加载群组配置"""
        self._group_configs = {}

        if not self.group_dir.exists():
            return

        for config_file in self.group_dir.glob("*.json"):
            try:
                with open(config_file, 'r', encoding='utf-8') as f:
                    config = json.load(f)
                    group_id = config_file.stem
                    self._group_configs[group_id] = config
            except Exception as e:
                self.log(f"加载群组配置失败 {config_file}: {e}", "warning")
                # 备份损坏的配置文件
                self._backup_corrupted_config(config_file)

    def config_exists(self) -> bool:
        """检查配置文件是否存在"""
        global_config_file = self.config_dir / "global_config.json"
        return global_config_file.exists()

    # 定时保存相关方法
    def _start_auto_save_task(self):
        """启动定时保存任务"""
        interval = self._global_config.get("auto_save_interval", 10) * 60  # 转换为秒
        if interval < 60:  # 最小1分钟
            interval = 60

        self._auto_save_task = asyncio.create_task(self._auto_save_loop(interval))
        self.log(f"定时保存任务已启动，间隔: {interval // 60} 分钟")

    async def _auto_save_loop(self, interval: int):
        """定时保存循环"""
        while self._is_running:
            try:
                await asyncio.sleep(interval)
                if self._is_running:  # 再次检查，避免在sleep期间被停止
                    await self.flush_dirty_configs()
            except asyncio.CancelledError:
                break
            except Exception as e:
                self.log(f"定时保存失败: {e}", "error")

    async def flush_dirty_configs(self):
        """刷新所有脏数据到磁盘"""
        dirty_count = 0

        # 保存脏账号配置
        for account_id in list(self._dirty_accounts):
            try:
                if account_id in self._account_configs:
                    await self._save_account_config_immediate(account_id, self._account_configs[account_id])
                    self._dirty_accounts.discard(account_id)
                    dirty_count += 1
            except Exception as e:
                self.log(f"保存账号配置失败 {account_id}: {e}", "error")

        # 保存脏群组配置
        for group_id in list(self._dirty_groups):
            try:
                if group_id in self._group_configs:
                    await self._save_group_config_immediate(group_id, self._group_configs[group_id])
                    self._dirty_groups.discard(group_id)
                    dirty_count += 1
            except Exception as e:
                self.log(f"保存群组配置失败 {group_id}: {e}", "error")

        if dirty_count > 0:
            self.log(f"已保存 {dirty_count} 个配置文件到磁盘")

    async def shutdown(self):
        """关闭配置管理器，保存所有配置"""
        self.log("正在保存所有配置...")
        self._is_running = False

        # 取消定时保存任务
        if self._auto_save_task:
            self._auto_save_task.cancel()
            try:
                await self._auto_save_task
            except asyncio.CancelledError:
                pass

        # 强制刷新所有脏数据
        await self.flush_dirty_configs()
        self.log("所有配置已保存")

    # 全局配置相关方法
    def get_global_config(self) -> Dict[str, Any]:
        """获取全局配置"""
        with self._global_config_lock:
            return self._global_config.copy()
    
    def get_superuser(self) -> List:
        """获取超级用户列表"""
        return self._global_config.get("superusers", [])
    
    def update_global_config_sync(self, updates: Dict[str, Any]):
        """同步更新全局配置，供同步入口安全持久化使用"""
        with self._global_config_lock:
            # 创建临时配置进行验证
            temp_config = self._global_config.copy()
            temp_config.update(updates)

            # 验证配置
            is_valid, errors = self._validator.validate_global_config(temp_config)
            if not is_valid:
                raise ValueError("全局配置验证失败: {}".format(', '.join(errors)))

            previous_config = self._global_config.copy()
            self._global_config.update(updates)
            try:
                self._save_global_config_sync()
            except Exception:
                # 持久化失败时恢复内存状态，避免误以为配置已保存。
                self._global_config = previous_config
                raise

    async def update_global_config(self, updates: Dict[str, Any]):
        """异步更新全局配置"""
        self.update_global_config_sync(updates)

    def _save_global_config_sync(self):
        """同步保存全局配置"""
        global_config_file = self.config_dir / "global_config.json"
        try:
            with open(str(global_config_file).replace(".json", "_tmp.json"), 'w', encoding='utf-8') as f:
                json.dump(self._global_config, f, indent=2, ensure_ascii=False)
            os.replace(str(global_config_file).replace(".json", "_tmp.json"), global_config_file)
        except Exception as e:
            self.log(f"保存全局配置失败: {e}", "error")
            raise

    async def _save_global_config(self):
        """保存全局配置"""
        self._save_global_config_sync()
    
    # 连接配置相关方法
    def get_connections_config(self) -> Dict[str, Dict[str, Any]]:
        """获取所有连接配置"""
        return self._connections_config.copy()
    
    def get_connection_config(self, connection_id: str) -> Optional[Dict[str, Any]]:
        """获取指定连接配置"""
        return self._connections_config.get(connection_id)
    
    async def save_connection_config(self, connection_id: str, config: Dict[str, Any]):
        """保存连接配置"""
        # 验证配置
        is_valid, errors = self._validator.validate_connection_config(config)
        if not is_valid:
            raise ValueError("连接配置验证失败: {}".format(', '.join(errors)))

        self._connections_config[connection_id] = config

        config_file = self.connections_dir / f"{connection_id}.json"
        try:
            with open(str(config_file).replace(".json", "_tmp.json"), 'w', encoding='utf-8') as f:
                json.dump(config, f, indent=2, ensure_ascii=False)
            os.replace(str(config_file).replace(".json", "_tmp.json"), config_file)
        except Exception as e:
            self.log(f"保存连接配置失败 {connection_id}: {e}", "error")
            raise
    
    async def delete_connection_config(self, connection_id: str):
        """删除连接配置"""
        if connection_id in self._connections_config:
            del self._connections_config[connection_id]
        
        config_file = self.connections_dir / f"{connection_id}.json"
        if config_file.exists():
            config_file.unlink()
    
    # 账号配置相关方法
    def get_all_account_configs(self) -> Dict[str, Dict[str, Any]]:
        """获取所有账号配置"""
        return self._account_configs.copy()
    
    async def get_account_config(self, account_id: str) -> Optional[Dict[str, Any]]:
        """获取账号配置"""
        config = self._account_configs.get(account_id)
        if not config:
            # 创建新的账号配置
            if await self.account_config_exists(account_id):
                self.logger.warning(f"账号配置 {account_id} 存在，但不再记录中！")
                raise ValueError(f"账号配置 {account_id} 获取失败！")
            else:
                config = ConfigTemplate.get_default_account_config(account_id)
                self._account_configs[account_id] = config
                await self.save_account_config(account_id, config)
        return config
    
    async def account_config_exists(self, account_id: str) -> bool:
        """检查账号配置是否存在"""
        return os.path.exists(self.account_dir / f"{account_id}.json")
    
    async def save_account_config(self, account_id: str, config: Dict[str, Any]):
        """保存账号配置（标记为脏数据，延迟写入）"""
        self._account_configs[account_id] = config
        self._dirty_accounts.add(account_id)

    async def _save_account_config_immediate(self, account_id: str, config: Dict[str, Any]):
        """立即保存账号配置到磁盘"""
        config_file = self.account_dir / f"{account_id}.json"
        try:
            with open(str(config_file).replace(".json", "_tmp.json"), 'w', encoding='utf-8') as f:
                json.dump(config, f, indent=2, ensure_ascii=False)
            os.replace(str(config_file).replace(".json", "_tmp.json"), config_file)
        except Exception as e:
            self.log(f"保存账号配置失败 {account_id}: {e}", "error")
    
    async def update_account_last_activity(self, account_id: str, group_id: Optional[str], activity_type: str):
        """更新账号最后活动时间"""
        config = await self.get_account_config(account_id)
        
        # 更新时间
        current_time = datetime.now().isoformat()
        if activity_type == "receive":
            config["last_receive_time"] = current_time
        elif activity_type == "send":
            config["last_send_time"] = current_time
        
            # 为什么要另外维护这个数字呢，是为了避免频繁使用数据库造成性能消耗，用读写换开销，但是查询指令使用数据库。先测测两个统计一不一样再说吧。
            count_info = config.get("send_count", {"date": None, "group": {"total": 0}, "private": 0})
            
            # 是否重置
            if count_info["date"] != datetime.now(timezone.utc).date().strftime("%Y-%m-%d"):
                count_info["date"] = datetime.now(timezone.utc).date().strftime("%Y-%m-%d")
                count_info["group"] = {"total": 0}
                count_info["private"] = 0
            
            if group_id:
                count_info["group"][group_id] = count_info["group"].get(group_id, 0) + 1
                count_info["group"]["total"] += 1
            else:
                count_info["private"] += 1
                
            config["send_count"] = count_info
        
        await self.save_account_config(account_id, config)
        
    async def get_recently_active_accounts(self, hours: int = 24) -> List[Dict[str, Any]]:
        """获取最近活跃的账号"""
        cutoff_time = datetime.now() - timedelta(hours=hours)

        active_accounts = []
        for account_id, config in self._account_configs.items():
            last_receive_time = config.get("last_receive_time", "1970-01-01T00:00:00")
            last_send_time = config.get("last_send_time", "1970-01-01T00:00:00")
            if not last_receive_time or not last_send_time:
                continue

            if datetime.fromisoformat(last_send_time) >= cutoff_time:
                active_accounts.append({
                    "account_id": account_id,
                    "last_receive_time": last_receive_time,
                    "last_send_time": last_send_time,
                    "send_count": config.get("send_count", {}),
                    "enabled": config.get("enabled", True),
                    "name": config.get("name", account_id)
                })

        return active_accounts
    
    async def set_account_enabled(self, account_id: str, enabled: bool):
        """设置账号启用状态"""
        config = await self.get_account_config(account_id)
        if not config:
            raise ValueError(f"账号 {account_id} 未找到")
        elif config["enabled"] == enabled:
            raise ValueError("账号 {} 已经是 {} 状态".format(account_id, '开启' if enabled else '关闭'))
        
        config["enabled"] = enabled
        await self.save_account_config(account_id, config)
        
    async def delete_account_config(self, account_id: str):
        """删除账号配置"""
        if account_id in self._account_configs:
            del self._account_configs[account_id]
        
        config_file = self.account_dir / f"{account_id}.json"
        if config_file.exists():
            config_file.unlink()
    
    # 群组配置相关方法
    def get_all_group_configs(self) -> Dict[str, Dict[str, Any]]:
        """获取所有群组配置"""
        return self._group_configs.copy()
    
    async def get_group_config(self, group_id: str) -> Optional[Dict[str, Any]]:
        """获取群组配置"""
        config = self._group_configs.get(group_id)
        if not config:
            if await self.group_config_exists(group_id):
                self.logger.warning(f"群组 {group_id} 存在，但不再记录中！")
                raise ValueError(f"群组 {group_id} 获取失败！")
            else:
                config = ConfigTemplate.get_default_group_config(group_id)
                self._group_configs[group_id] = config
                await self.save_group_config(group_id, config)
        return config
    
    async def group_config_exists(self, group_id: str) -> bool:
        """判断群组配置是否存在"""
        return os.path.exists(f"config/group_configs/{group_id}.json")
    
    async def save_group_config(self, group_id: str, config: Dict[str, Any]):
        """保存群组配置（标记为脏数据，延迟写入）"""
        # 验证配置
        is_valid, errors = self._validator.validate_group_config(config)
        if not is_valid:
            raise ValueError("群组配置验证失败: {}".format(', '.join(errors)))

        self._group_configs[group_id] = config
        self._dirty_groups.add(group_id)

    async def _save_group_config_immediate(self, group_id: str, config: Dict[str, Any]):
        """立即保存群组配置到磁盘"""
        config_file = self.group_dir / f"{group_id}.json"
        try:
            with open(str(config_file).replace(".json", "_tmp.json"), 'w', encoding='utf-8') as f:
                json.dump(config, f, indent=2, ensure_ascii=False)
            os.replace(str(config_file).replace(".json", "_tmp.json"), config_file)
        except Exception as e:
            self.log(f"保存群组配置失败 {group_id}: {e}", "error")
            raise

    async def delete_group_config(self, group_id: str):
        """删除群组配置"""
        if group_id in self._group_configs:
            del self._group_configs[group_id]

        config_file = self.group_dir / f"{group_id}.json"
        if config_file.exists():
            config_file.unlink()

    # 群组配置相关方法
    def get_all_group_configs(self) -> Dict[str, Dict[str, Any]]:
        """获取所有群组配置"""
        return self._group_configs.copy()

    async def update_group_last_message_time(self, group_id: str, bot_id: str = None):
        """更新群组最后消息时间"""
        config = await self.get_group_config(group_id)
        if not config:
            raise ValueError("群组不存在")

        # 更新最后消息时间和bot_id
        config["last_message_time"] = datetime.now().isoformat()
        if bot_id is not None:
            config["last_message_bot_id"] = bot_id
        await self.save_group_config(group_id, config)
        
        
    async def get_recently_active_groups(self, hours: int = 24) -> List[Dict[str, Any]]:
        """获取最近活跃的群组"""
        cutoff_time = datetime.now() - timedelta(hours=hours)

        active_groups = []
        for group_id, config in self._group_configs.items():
            last_message_time = config.get("last_message_time", "1970-01-01T00:00:00")
            if not last_message_time:
                continue
            if datetime.fromisoformat(last_message_time) >= cutoff_time:
                active_groups.append({
                    "group_id": group_id,
                    "last_message_time": last_message_time,
                    "last_message_bot_id": config.get("last_message_bot_id")
                })

        return active_groups

    async def set_group_expire_time(self, group_id: str, expire_days: int):
        """设置群组到期时间"""
        config = await self.get_group_config(group_id)
        if not config:
            raise ValueError("群组不存在")

        old_expire_time = config.get("expire_time", -1)

        if expire_days == -1:
            new_expire_time = -1
        else:
            expire_date = datetime.now() + timedelta(days=expire_days)
            new_expire_time = expire_date.isoformat()

        config["expire_time"] = new_expire_time
        await self.save_group_config(group_id, config)

        # 记录操作日志
        self.logger.op.info(f"群组到期时间修改 - 群号: {group_id}, 原到期时间: {old_expire_time}, 新到期时间: {new_expire_time}")

    async def is_group_expired(self, group_id: str) -> bool:
        """检查群组是否已过期"""
        config = await self.get_group_config(group_id)
        if not config:
            return False

        expire_time = config.get("expire_time", -1)
        if expire_time == -1:
            return False

        try:
            expire_date = datetime.fromisoformat(expire_time)
            if expire_date.tzinfo is None:
                expire_date = expire_date.astimezone()  # 不带时区按本机时间算
            return datetime.now(timezone.utc) > expire_date
        except (ValueError, TypeError):
            return False
        
    async def set_group_enabled(self, group_id: str, enabled: bool):
        """设置群组启用状态"""
        config = await self.get_group_config(group_id)
        if not config:
            raise ValueError(f"群组 {group_id} 未找到")
        elif config["enabled"] == enabled:
            raise ValueError("群组 {} 已经是 {} 状态".format(group_id, '开启' if enabled else '关闭'))
        
        config["enabled"] = enabled
        await self.save_group_config(group_id, config)

    # 黑名单管理
    async def add_to_blacklist(self, item_type: str, item_id: str):
        """添加到黑名单"""

        if item_type not in ["groups", "users"]:
            raise ValueError("item_type must be 'groups' or 'users'")

        blacklist = self._global_config.get("blacklist", {})
        if item_type not in blacklist:
            blacklist[item_type] = []

        if item_id not in blacklist[item_type]:
            blacklist[item_type].append(item_id)
            self._global_config["blacklist"] = blacklist
            await self._save_global_config()

            # 记录操作日志
            self.logger.op.info(f"黑名单添加 - 类型: {item_type}, ID: {item_id}")

    async def remove_from_blacklist(self, item_type: str, item_id: str):
        """从黑名单移除"""
        if item_type not in ["groups", "users"]:
            raise ValueError("item_type must be 'groups' or 'users'")

        blacklist = self._global_config.get("blacklist", {})
        if item_type in blacklist and item_id in blacklist[item_type]:
            blacklist[item_type].remove(item_id)
            self._global_config["blacklist"] = blacklist
            await self._save_global_config()

            # 记录操作日志
            self.logger.op.info(f"黑名单移除 - 类型: {item_type}, ID: {item_id}")

    def is_in_blacklist(self, item_type: str, item_id: str) -> bool:
        """检查是否在黑名单中"""
        if item_type not in ["groups", "users"]:
            return False

        blacklist = self._global_config.get("blacklist", {})
        return item_id in blacklist.get(item_type, [])

    # 超级用户管理
    async def add_superuser(self, user_id: str):
        """添加超级用户"""
        superusers = self.get_superuser()
        if user_id not in superusers:
            superusers.append(user_id)
            self._global_config["superusers"] = superusers
            await self._save_global_config()

    async def remove_superuser(self, user_id: str):
        """移除超级用户"""
        superusers = self.get_superuser()
        if user_id in superusers and len(superusers) > 1:  # 保证至少有一个超级用户
            superusers.remove(user_id)
            self._global_config["superusers"] = superusers
            await self._save_global_config()
            return True
        return False

    def is_superuser(self, user_id: str) -> bool:
        """检查是否为超级用户"""
        assert isinstance(user_id, (str, int))
        if isinstance(user_id, int):
            user_id = str(user_id)
        superusers = self.get_superuser()
        return user_id in superusers
    
    # 别名管理
    async def _add_alias(self, aliases: Dict[str, List[str]], alias_str: str, target: str):
        all_targets = set(aliases.keys())
        all_aliases = set()
        for alias_list in aliases.values():
            all_aliases.update(alias_list)

        trigger_prefix = self._global_config.get("trigger_prefix")
        forbidden_prefix = trigger_prefix[0] if isinstance(trigger_prefix, str) and trigger_prefix else None
        alias_list = [a for a in alias_str.replace("，", ",").split(",") if a.strip()]
        target_clean = target.strip() if isinstance(target, str) else target
        if forbidden_prefix and target_clean and isinstance(target_clean, str) and target_clean[0] == forbidden_prefix:
            raise ValueError(f"目标指令 {target_clean} 不能以 {forbidden_prefix} 开头")
        for alias in alias_list:
            alias_clean = alias.strip()
            if alias_clean in all_targets and alias_clean != target:
                raise ValueError(f"别名 {alias_clean} 已作为原指令存在！")
            if alias_clean in all_aliases:
                raise ValueError(f"别名 {alias_clean} 已作为其他指令别名！")
            if target not in aliases:
                aliases[target] = []
            if alias_clean not in aliases[target]:
                aliases[target].append(alias_clean)
            else:
                raise ValueError(f"别名 {alias_clean} 已作为 {target} 的别名！")
        return aliases
    
    async def _remove_alias(self, aliases: Dict[str, List[str]], alias: str, target: str):
        if target in aliases and alias in aliases[target]:
            aliases[target].remove(alias)
            if not aliases[target]:
                del aliases[target] # 如果原本是转移别名，清空了会把原名放出来，需要注意
            return aliases
        return None
    
    async def add_global_alias(self, alias: str, target: str):
        """添加全局别名"""
        aliases = self._global_config.get("global_aliases", {})
        new_aliases = await self._add_alias(aliases, alias, target)
        if new_aliases:
            self._global_config["global_aliases"] = new_aliases
            await self._save_global_config()
            
    async def remove_global_alias(self, alias: str, target: str):
        """移除全局别名"""
        aliases = self._global_config.get("global_aliases", {})
        new_aliases = await self._remove_alias(aliases, alias, target)
        if new_aliases:
            self._global_config["global_aliases"] = new_aliases
            await self._save_global_config()
            
    async def add_account_alias(self, account_id: str, alias: str, target: str):
        """添加账号别名"""
        account_config = await self.get_account_config(account_id)
        if not account_config:
            raise ValueError(f"账号 {account_id} 未找到")
        aliases = account_config.get("aliases", {})
        new_aliases = await self._add_alias(aliases, alias, target)
        if new_aliases:
            account_config["aliases"] = new_aliases
            await self.save_account_config(account_id, account_config)
            
    async def remove_account_alias(self, account_id: str, alias: str, target: str):
        """移除账号别名"""
        account_config = await self.get_account_config(account_id)
        if not account_config:
            raise ValueError(f"账号 {account_id} 未找到")
        aliases = account_config.get("aliases", {})
        new_aliases = await self._remove_alias(aliases, alias, target)
        if new_aliases:
            account_config["aliases"] = new_aliases
            await self.save_account_config(account_id, account_config)
            
    async def add_group_alias(self, group_id: str, alias: str, target: str):
        """添加群组别名"""
        group_config = await self.get_group_config(group_id)
        if not group_config:
            raise ValueError(f"群组 {group_id} 未找到")
        aliases = group_config.get("aliases", {})
        new_aliases = await self._add_alias(aliases, alias, target)
        if new_aliases:
            group_config["aliases"] = new_aliases
            await self.save_group_config(group_id, group_config)
            
    async def remove_group_alias(self, group_id: str, alias: str, target: str):
        """移除群组别名"""
        group_config = await self.get_group_config(group_id)
        if not group_config:
            raise ValueError(f"群组 {group_id} 未找到")
        aliases = group_config.get("aliases", {})
        new_aliases = await self._remove_alias(aliases, alias, target)
        if new_aliases:
            group_config["aliases"] = new_aliases
            await self.save_group_config(group_id, group_config)
    
    # 过滤词管理
    async def add_global_filter(self, filter_type: str, word: str):
        """添加全局过滤词"""
        if filter_type not in ["receive_filters", "send_filters", "prefix_protections"]:
            raise ValueError("Invalid filter_type")

        filters = self._global_config.get("global_filters", {})
        if filter_type not in filters:
            filters[filter_type] = []

        if word not in filters[filter_type]:
            filters[filter_type].append(word)
            self._global_config["global_filters"] = filters
            await self._save_global_config()

    async def remove_global_filter(self, filter_type: str, word: str):
        """移除全局过滤词"""
        if filter_type not in ["receive_filters", "send_filters", "prefix_protections"]:
            raise ValueError("Invalid filter_type")

        filters = self._global_config.get("global_filters", {})
        if filter_type in filters and word in filters[filter_type]:
            filters[filter_type].remove(word)
            self._global_config["global_filters"] = filters
            await self._save_global_config()
            
    async def list_global_filters(self) -> Dict[str, List[str]]:
        """列出全局过滤词"""
        filters = self._global_config.get("global_filters", {})
        return filters

    async def add_group_filter(self, group_id: str, filter_level: str, word: str):
        """添加群组过滤词"""
        if filter_level not in ["superuser_filters", "admin_filters"]:
            raise ValueError("filter_level must be 'superuser_filters' or 'admin_filters'")

        config = await self.get_group_config(group_id)

        filters = config.get("filters", {})
        if filter_level not in filters:
            filters[filter_level] = []

        if word not in filters[filter_level]:
            filters[filter_level].append(word)
            config["filters"] = filters
            await self.save_group_config(group_id, config)

    async def remove_group_filter(self, group_id: str, filter_level: str, word: str):
        """移除群组过滤词"""
        if filter_level not in ["superuser_filters", "admin_filters"]:
            raise ValueError("filter_level must be 'superuser_filters' or 'admin_filters'")

        config = await self.get_group_config(group_id)
        if not config:
            return

        filters = config.get("filters", {})
        if filter_level in filters and word in filters[filter_level]:
            filters[filter_level].remove(word)
            config["filters"] = filters
            await self.save_group_config(group_id, config)
            
    async def list_group_filters(self, group_id: str) -> Dict[str, List[str]]:
        """列出群组过滤词"""
        config = await self.get_group_config(group_id)
        if not config:
            return {}

        filters = config.get("filters", {})
        return filters

    # 配置验证
    def validate_connection_config(self, config: Dict[str, Any]) -> bool:
        """验证连接配置"""
        required_fields = ["name", "description", "client_endpoint", "target_endpoints", "enabled"]

        for field in required_fields:
            if field not in config:
                return False

        # 验证端点格式
        if not config["client_endpoint"].startswith("ws://"):
            return False

        if not isinstance(config["target_endpoints"], list) or len(config["target_endpoints"]) == 0:
            return False

        for endpoint in config["target_endpoints"]:
            if not endpoint.startswith("ws://"):
                return False

        return True


    async def setup_initial_config(self):
        """设置初始配置"""
        print("创建默认配置文件...")

        # 确保目录存在
        self._ensure_directories()

        # 创建默认全局配置
        self._global_config = ConfigTemplate.get_default_global_config()
        await self._save_global_config()

        # 创建示例连接配置
        example_connection = ConfigTemplate.get_default_connection_config()
        await self.save_connection_config("default", example_connection)

        print("配置文件创建完成！")
        print("请编辑以下配置文件：")
        print(f"- 全局配置: {self.config_dir}/global_config.json")
        print(f"- 连接配置: {self.connections_dir}/default.json")
