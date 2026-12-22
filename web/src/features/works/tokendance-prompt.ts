// URL 解析只做校验。观猹按原始字符串匹配，不能用 URL.href 重写地址。
export function validAppUrl(value: string): boolean {
  if (value.length > 300 || !/^https?:\/\/[^/\s?#][^\s#]*$/i.test(value))
    return false;
  try {
    const url = new URL(value);
    return (
      !url.username &&
      !url.password &&
      !Array.from(url.searchParams.keys()).some((name) =>
        /^(td_key|apik|api[-_]?key|access_token|token)$/i.test(name),
      )
    );
  } catch {
    return false;
  }
}

export function buildTokenDancePrompt(appUrl: string, modelSlug: string) {
  return `请直接在当前项目中接入 LinkGen 年度 Vibe 小赏的观猹（TokenDance）赛道。先检查项目，再修改代码并运行测试。

作品 App URL（固定归因地址）：${appUrl}
固定模型 ID：${modelSlug}

1. 检查现有 AI 调用
盘点对话、流式、工具调用和摘要等模型请求。保留原有玩法、路由和流式交互，只改必要的接入代码。用 https://tokendance.space/gateway/v1/models 核对该 ID 和 supported_protocols，协议见 https://tokendance.space/docs/ai-integration.md 。若模型不支持已有能力、浏览器跨域受限或需要暴露服务端机密，请说明受影响功能并先确认方案，不要静默换模型、删功能或回退到作者的 Key。

2. 读取玩家自己的 Key
活动站负责授权。玩家点击「开始玩」后，从 location.hash 读取 td_key，兼容 #td_key=… 和已有路由后追加的 #/game?level=2&td_key=… 。在路由和埋点启动前提取，解码一次，再用 history.replaceState 只移除 td_key，保留原路由、查询参数和 history.state。
无 Key 时仍显示作品，提供遮罩输入框，让玩家从活动站「我的」页复制自己的 Key 后手动粘贴。允许清除或更换。没有 Key 不发模型请求，不在页面加载时自动消耗额度。
Key 只留在当前页面内存中，仅用于请求官方网关。禁止硬编码、持久化、写入请求 URL、日志、埋点或错误报告，不传给其他服务。不要向我索取真实 Key。

3. 请求与计量
作品直连观猹网关，不自建授权或代理。标准对话使用 POST https://tokendance.space/gateway/v1/chat/completions
每次模型调用（包括流式、辅助生成和工具后续轮次）都带上以下请求头
Authorization: Bearer <运行时取得的玩家 Key>
X-App-URL: ${appUrl}
请求体 model 固定为 ${modelSlug}，界面标明模型和消耗玩家额度，不提供模型切换。归因地址必须逐字使用上面的固定值，保留大小写、路径和末尾斜杠，不要从 location.href 推导。

4. 错误与验收
优先按响应头 TokenDance-Recovery-Action 提示。reauthorize_api_key 引导检查绑定，top_up_balance 提示余额不足，api_key_quota 提示查看额度周期。错误信息需脱敏，流式输出后不自动重放。
用模拟请求测试自动读取、已有 Hash 路由、无 Key、手动粘贴和异常情况，核对模型与请求头。列出修改文件、已通过测试及待验证项。作者打开自己的作品时可手动粘贴自测。另请已绑定的非作者玩家从「开始玩」实测自动接入，核对活动站「我的」中该 App URL 的用量增量。未实际验证的步骤请明确标注。`;
}
