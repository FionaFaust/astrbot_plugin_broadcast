# -*- coding: utf-8 -*-
"""QQ 广播助手插件

为 QQ 平台（NapCat / OneBot v11，AstrBot aiocqhttp 适配器）提供广播能力：

1. 定时群发：在配置的时间（24 时制）自动向白名单群聊发送预设内容；
2. 启动通知：机器人启动且 aiocqhttp 适配器连接成功后，向所有群聊发送预设通知；
3. 指令广播：/广播 {群聊id} {内容} 向白名单群聊发送；/广播 {个人id} {内容} 向个人发送。

作者: 艾珀莉亚 (FionaFaust)
"""

import asyncio
from datetime import datetime

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import MessageChain, filter, AstrMessageEvent
from astrbot.api.star import Context, Star
from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_platform_adapter import (
    AiocqhttpAdapter,
)

# 定时任务检查间隔（秒）
CHECK_INTERVAL = 20
# 等待适配器连接的最长次数（每次间隔 2 秒）
MAX_WAIT_ROUNDS = 60


class BroadcastPlugin(Star):
    """QQ 广播助手插件"""

    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self._sent_today = False  # 当日定时消息是否已发送标记

        # 启动定时群发任务
        if self.config.get("enable_scheduled", False):
            asyncio.create_task(self._scheduled_loop())
            logger.info("定时群发任务已启动")

    # ==================== 工具方法 ====================

    async def _get_aiocqhttp_platform(self):
        """获取 aiocqhttp 适配器实例，未找到返回 None"""
        try:
            insts = self.context.platform_manager.get_insts()
            for p in insts:
                if isinstance(p, AiocqhttpAdapter):
                    return p
        except Exception as e:
            logger.error(f"获取 aiocqhttp 平台实例失败: {e}")
        return None

    def _build_group_umo(self, group_id: str) -> str:
        """构造群聊 unified_msg_origin"""
        return f"aiocqhttp:group:{group_id}"

    def _build_private_umo(self, user_id: str) -> str:
        """构造私聊 unified_msg_origin"""
        return f"aiocqhttp:private:{user_id}"

    def _get_whitelist(self) -> list:
        """获取白名单群聊 ID 列表（统一转为字符串）"""
        raw = self.config.get("scheduled_group_ids", []) or []
        return [str(g).strip() for g in raw if str(g).strip()]

    # ==================== 功能一：定时群发 ====================

    async def _scheduled_loop(self):
        """定时任务主循环：每分钟检查是否到达设定时间"""
        while True:
            try:
                if not self.config.get("enable_scheduled", False):
                    await asyncio.sleep(CHECK_INTERVAL)
                    continue

                now = datetime.now().strftime("%H:%M")
                target = str(self.config.get("scheduled_time", "08:00")).strip()

                if now == target and not self._sent_today:
                    await self._send_scheduled()
                    self._sent_today = True
                elif now != target:
                    # 时间已过/未到，重置当日标记以便次日再次发送
                    self._sent_today = False
            except Exception as e:
                logger.error(f"定时任务异常: {e}")
            await asyncio.sleep(CHECK_INTERVAL)

    async def _send_scheduled(self):
        """执行定时群发：向白名单群聊发送预设内容"""
        content = str(self.config.get("scheduled_content", "")).strip()
        whitelist = self._get_whitelist()

        if not content:
            logger.warning("定时发送内容为空，已跳过本次发送")
            return
        if not whitelist:
            logger.warning("白名单群聊列表为空，已跳过本次发送")
            return

        success, failed = 0, 0
        for gid in whitelist:
            try:
                await self.context.send_message(
                    self._build_group_umo(gid), MessageChain().message(content)
                )
                success += 1
                logger.info(f"定时消息已发送到群 {gid}")
            except Exception as e:
                failed += 1
                logger.error(f"定时消息发送到群 {gid} 失败: {e}")
        logger.info(f"定时群发完成: 成功 {success} 个群, 失败 {failed} 个群")

    # ==================== 功能二：启动通知 ====================

    @filter.on_astrbot_loaded()
    async def on_astrbot_loaded(self):
        """AstrBot 初始化完成时触发，等待适配器连接后发送启动通知"""
        if not self.config.get("enable_startup", False):
            return
        asyncio.create_task(self._startup_notify())

    async def _startup_notify(self):
        """等待 aiocqhttp 适配器连接成功，然后向所有群聊发送启动通知"""
        platform = None
        # 轮询等待适配器及其客户端就绪
        for _ in range(MAX_WAIT_ROUNDS):
            platform = await self._get_aiocqhttp_platform()
            if platform is not None:
                try:
                    client = platform.get_client()
                    if client is not None:
                        break
                except Exception:
                    pass
            await asyncio.sleep(2)

        if platform is None:
            logger.error("启动通知: aiocqhttp 适配器未就绪，跳过发送")
            return

        content = str(self.config.get("startup_content", "机器人已启动")).strip()
        if not content:
            logger.warning("启动通知内容为空，跳过发送")
            return

        try:
            client = platform.get_client()
            groups = await client.api.call_action("get_group_list")
            group_list = groups or []
            sent = 0
            for g in group_list:
                gid = g.get("group_id")
                if gid is None:
                    continue
                try:
                    await self.context.send_message(
                        self._build_group_umo(str(gid)),
                        MessageChain().message(content),
                    )
                    sent += 1
                except Exception as e:
                    logger.error(f"启动通知发送到群 {gid} 失败: {e}")
            logger.info(f"启动通知完成: 已发送到 {sent}/{len(group_list)} 个群聊")
        except Exception as e:
            logger.error(f"启动通知发送失败: {e}")

    # ==================== 功能三：指令广播 ====================

    @filter.command("广播")
    async def broadcast(self, event: AstrMessageEvent, target_id: str = "", content: str = ""):
        """广播指令

        用法:
          /广播 {群聊id} {内容}  —— 向白名单内的指定群聊发送消息
          /广播 {个人id} {内容}  —— 向指定个人发送消息
        """
        # 参数兜底：若自动解析不完整，则手动解析消息文本
        if not target_id or not content:
            msg = event.message_str
            # 去掉指令前缀（兼容 /广播 前缀）
            for prefix in ("/广播", "/broadcast"):
                if msg.startswith(prefix):
                    msg = msg[len(prefix):].strip()
                    break
            parts = msg.split(maxsplit=1)
            if len(parts) < 2:
                yield event.plain_result("用法: /广播 {群聊id或个人id} {内容}")
                return
            target_id, content = parts[0].strip(), parts[1].strip()

        if not target_id.isdigit():
            yield event.plain_result(f"目标 ID 格式错误: {target_id}（应为数字）")
            return
        if not content:
            yield event.plain_result("广播内容不能为空")
            return

        platform = await self._get_aiocqhttp_platform()
        if platform is None:
            yield event.plain_result("错误: aiocqhttp 适配器未连接")
            return

        try:
            client = platform.get_client()
            # 先尝试作为群聊目标（并校验白名单）
            try:
                await client.api.call_action("get_group_info", group_id=int(target_id))
                is_group = True
            except Exception:
                is_group = False

            if is_group:
                # 群聊目标：必须位于白名单中
                whitelist = self._get_whitelist()
                if target_id not in whitelist:
                    yield event.plain_result(f"群 {target_id} 不在白名单中，无法广播")
                    return
                umo = self._build_group_umo(target_id)
                target_desc = f"群 {target_id}"
            else:
                # 个人目标：直接私聊发送
                umo = self._build_private_umo(target_id)
                target_desc = f"个人 {target_id}"

            await self.context.send_message(umo, MessageChain().message(content))
            logger.info(f"广播成功: {content} -> {target_desc}")
            yield event.plain_result(f"✅ 已发送到{target_desc}: {content}")
        except Exception as e:
            logger.error(f"广播失败: {e}")
            yield event.plain_result(f"广播失败: {e}")

    # ==================== 生命周期 ====================

    async def terminate(self):
        """插件被卸载/停用时调用"""
        logger.info("QQ 广播助手插件已卸载")
