/**
 * Chinese purpose lines for the Skill packages and MCP servers/tools that ship
 * with the platform. Unknown entries fall back to the description supplied by
 * the package or MCP server, so newly installed items still render.
 */
export const SKILL_PURPOSES: Record<string, string> = {
  bank_transaction_audit:
    '银行流水与付款交易异常审计：用确定性规则（重复付款、大额、短期重复）结合原始凭证定位并复核异常。',
  'demo-hello-skill': '演示技能：验证 ZIP 导入流程，被要求打招呼时使用。',
  'web-design-guidelines':
    '按 Web Interface Guidelines 审查界面：检查可访问性、设计规范与最佳实践。',
}

export const MCP_SERVER_PURPOSES: Record<string, string> = {
  'postgrad-documents':
    '考研资料文档处理：解析导入的 PDF/DOCX/文本，并把已复核内容导出为 DOCX。',
  'postgrad-exam-knowledge':
    '考研知识图谱与题库：查询考纲、知识点与先修关系，记录练习，提交待管理员审核的题目和关系。',
  'postgrad-notification':
    '通知投递：白名单邮件与企业微信群消息，默认演练、按幂等键重试，不泄露密钥。',
  'postgrad-research':
    '外部资料调研：网页搜索、抓取白名单公网页面、对给定校园地址做地理编码。',
}

/** Keyed by the tool suffix after ``mcp__<server>__``. */
export const MCP_TOOL_PURPOSES: Record<string, string> = {
  export_docx: '把已复核的文本导出为 DOCX 文件。',
  parse_document: '解析导入的 PDF、DOCX 或文本，不会把来源标记为已验证。',
  find_questions: '按课程检索题库，并明确标注题目的可信度。',
  get_prerequisites: '查询已验证知识点的先修关系（先学什么、后学什么）。',
  get_syllabus: '读取某门课程已验证的章节与知识点树。',
  ping: '检查 MCP 服务健康状态及管理工具是否开放。',
  propose_node: '提交一个待管理员审核的知识点提案。',
  propose_relation: '提交两个已验证知识点之间的待审核关系。',
  record_attempt: '记录一次练习，并返回题目与用户的统计。',
  save_verified_question: '保存带来源、版权与可信度标注的题目。',
  search_knowledge: '检索某门课程中已验证的知识点。',
  get_delivery_status: '按幂等键或投递 ID 查询通知投递状态。',
  send_email: '向白名单用户发送（或演练）纯文本邮件。',
  send_wecom_group: '向白名单企业微信群发送（或演练）文本消息。',
  fetch_public_page: '抓取白名单内的公网 HTTPS 页面，并遵守 robots.txt。',
  geocode_campus: '对显式提供的校园地址做地理编码，不推断校区。',
  search_web: '在管理员配置后使用 Brave 搜索网页，摘要仍需核实。',
}

export function skillPurpose(name: string, description: string): string {
  return SKILL_PURPOSES[name] || description.trim() || '该 Skill 未登记用途说明。'
}

export function mcpServerPurpose(name: string): string {
  return MCP_SERVER_PURPOSES[name] || '该 MCP 服务未登记用途说明。'
}

export function mcpToolPurpose(name: string, fallback = ''): string {
  const suffix = name.split('__').pop() || name
  return MCP_TOOL_PURPOSES[suffix] || fallback.trim() || '该 MCP 工具未登记用途说明。'
}
