# HZTownGas 开发与迭代规划文档

> 记录时间：2026-12-20  
> 基线版本：`hztowngas` v1.0.6  
> 对齐参考：[`lovelyelfpop/suzhou_towngas`](https://github.com/lovelyelfpop/suzhou_towngas) v0.11.0、[`525815266/YYB-Go-Enhanced`](https://github.com/525815266/YYB-Go-Enhanced) v0.3.28

---

## 1. 背景与现状对比

`suzhou_towngas` v0.11.0 已重构为与本项目完全同源的微信 H5 协议栈（`weixin.towngasvcc.com` + `/vcc-oauth/oauth/authorize2/*` + `/nv1/vcc-cbs/*` + MD5 盐值签名），并在此基础上扩展了组织/户号自动发现、多接口业务数据、持久化缓存和更丰富的传感器实体。

| 维度 | 当前 `hztowngas` (v1.0.6) | 参考 `suzhou_towngas` (v0.11.0) | 后续策略 |
| --- | --- | --- | --- |
| 地区支持 | 硬编码杭州 `pe92a8wechatYH0105` | 硬编码苏州 `pe92a8wechatSU0105` | **超越对齐**：支持全国 121+ 家港华公司选择 + 自定义 `clientid` |
| 户号配置 | 需手动登录网页抓取 `subsId` / `subsCode` | 扫码后自动查 `orgList` + `queryBindList` 下拉选择，保留手动兜底 | **吸收**：并增加 `childOrgList` 合并母/子公司户号 |
| 业务接口 | 仅 `/charge/preCheck` | 6 个接口（组织、绑定列表、preCheck、阶梯气价、历史账单、NB 每日用气） | **分阶段吸收**，附属接口按能力降级 |
| 传感器实体 | 1 个（燃气表累计读数） | 14 个（余额、欠费、账单、读数、当前气价、日用量、汇总等） | **按需吸收**，兼容单月/双月抄表口径 |
| 手动刷新按钮 | 有（`button.py`）+ 刷新计划时间属性 | 无 | **保留本项目优势** |
| 本地持久化 | 无 | HA `Store`（账单 36 条 / 日用量 365 天） | **吸收** |
| 诊断与测试 | 无 | `diagnostics.py`、`icons.json`、`tests/` 单元测试 | **吸收** |

---

## 2. 接口调研与实测清单

已授权的 CBS 业务查询使用新版微信 H5 请求格式。每次 GET 都生成新的 `timestamp` 和 16 位 `nonce`。响应可以是明文 JSON 或 `encryptData` 封装的 JSON。客户端先解析响应，再判断是否需要刷新令牌。仅在服务器明确返回 `resultCode=1` 且提示验签失败时，按旧格式重试一次。每次查询最多刷新一次令牌。

免登录的地区、组织查询以及 OAuth 令牌刷新继续使用原有签名。过滤掉值为 `None` 或空字符串的字段及 `sign` 本身，按 key 字典序拼接 `key+value`，尾部追加 `SIGN_SALT`，取 MD5 大写。

新版协议格式参考 [suzhou_towngas 0.12.0](https://github.com/lovelyelfpop/suzhou_towngas/tree/57ef5e5cdb048315c84d435340567e2a27d3030c)。本集成使用 Home Assistant 已有的 `cryptography` 库。独立测试环境需先安装该库，再运行 `python -m unittest discover -s tests`。

> 注：实测使用系统默认 SSL 证书校验（标准 `ssl.create_default_context()`）可正常访问 `weixin.towngasvcc.com`，后续可移除 `verify_ssl=False` 与自定义不校验 SSL 上下文。

### 2.1 OAuth 授权接口

| 接口 | 方法 | 说明与实测注意事项 |
| --- | --- | --- |
| `/vcc-oauth/oauth/authorize2/union?clientid=<cid>&redirectUri=https://weixin.towngasvcc.com/h5-gas/` | GET（禁止重定向） | 返回 `302 Location` 为 `open.weixin.qq.com/connect/oauth2/authorize?...&scope=snsapi_base&state=...#wechat_redirect`。**实测后端强校验 `redirectUri`**，传入自定义地址会返回 `{"resultCode":"90134","resultMsg":"redirect uri不匹配"}`，无法通过修改回调地址直连 HA。 |
| `/vcc-oauth/oauth/authorize2/accessToekn?authCode=<code>` | POST | 注意官方路径拼写为 `accessToekn`。换取 `access_token`、`refresh_token`、`expires_in`。 |
| `/vcc-oauth/oauth/authorize2/refreshToken?timestamp=&refreshToken=&sign=` | POST | 独立定时器保活并可能轮换 `refresh_token`。 |

### 2.2 地区与组织发现接口（免 Token）

| 接口 | 来源 | 用途 | 实测状态 |
| --- | --- | --- | --- |
| `GET /nv1/vcc-cbs/conf/env?clientid=<cid>` | 微信 H5 | 校验 `clientid` 是否有效，返回 `apiHost`、`oauthHost`、`webUiHost`、`appid`、`clientName`、`channelType` | **已实测**：全部微信渠道均共用 `https://weixin.towngasvcc.com` |
| `GET /nv1/vcc-cbs/org/orgList?clientid=<cid>&funCode=&lat=&lont=` | 微信 H5 | 返回该 `clientid` 关联的燃气公司列表（含 `orgId`、`orgCode`、`orgName`、`shortName`） | **已实测**：传单地区返回该公司；传 `pe92a8wechatWJ0105` 返回全国 **154** 家公司 |
| `GET /nv1/vcc-cbs/org/childOrgList?orgId=<orgId>` | 微信 H5 | 查询母公司下挂子公司 | **已实测**：杭州 `YH0105` 返回 `YH0105`（杭州港华临平区）与 `YH2001`（余杭港华余杭区）；苏州 `SU0105` 返回空列表 |
| `GET /nv1/vcc-cbs/org/orgById?orgId=<orgId>` | 微信 H5 | 查询单个燃气公司详情 | **已实测** |
| `GET https://www.towngas.com.cn/dev-api/site/type/site/list?pageNum=1&pageSize=10000&typeId=483` | 港华官网 | 返回全国 122 家站点，`siteBusinessListMobile[].businessPath` 包含官方移动端 H5 入口及 `clientid` | **已实测**：提取出 50 个唯一 `clientid`，`/conf/env` 通过率 50/50（100%） |

### 2.3 户号与业务数据接口（需 Bearer Token）

| 接口 | 关键参数 | 返回数据 / 对应实体 | 杭州 (`YH0105`) 验证状态 |
| --- | --- | --- | --- |
| `GET /nv1/vcc-cbs/usersubs/queryBindList` | `isPay=N`, `orgId` | 微信用户已绑定的户号列表（`subsId`、`subsCode`、`subsName`、`subsAddr`、`resType="12"`、`nbFlag="Y"`、`orgId`） | **已实测生效**（返回绑定户号及实际子公司 `orgId` 如 `YH2001`） |
| `GET /nv1/vcc-cbs/charge/preCheck` | `subsId` | 累计读数 `readingRptList[0].currReading`（月初兜底 `gasFee.currReading`）、余额 `savingSum`、欠费 `totalGasFee`/`totalBizFee`/`totalFee` | **线上运行中**。注意：`preCheck` 返回体中的 `orgId` 可能与 `/org/orgList` 不一致或缺失，**必须以 `/org/orgList` 获取的 `orgId` 为准** |
| `GET /nv1/vcc-cbs/charge/gasStepFee` | `subsId`, `orgId` | 当前阶梯气价（`buyamount`、`stepList`），可直接作为 HA 能源页燃气单价实体（`CNY/m³`） | **已实测生效**（返回 `buyamount` 与完整 `stepList`） |
| `GET /nv1/vcc-cbs/charge/queryHistoryFee` | `orgId`, `subsId`, `pageSize`, `pageIndex=1` | 历史账单（用量、费用、起止表数、抄表日、`stepFeeResults` 阶梯明细、结清状态） | **已实测生效**（确认杭州为**单月抄表**） |
| `GET /nv1/vcc-cbs/gasConsumption/queryNbuserRecordreport` | `subsCode`, `orgId`, `beginTime`, `endTime` | NB 燃气表每日用气量、起止读数、当日单价（最多 90 天） | **已实测生效并已集成** |
| `GET /nv1/vcc-cbs/gasConsumption/queryNbuserRecordYrmonth` | `subsCode`, `orgId` | NB 表累计汇总（`monthAmount`、`allAmount`、`unpaidSum`、`savingSum`） | **已实测生效并已集成** |
| `GET /nv1/vcc-cbs/gasConsumption/queryNbuserUsedGas` | `subsCode`, `orgId`, `queryType` (`1`=全部, `2`=近6月), `month` | NB 表月度用气与阶梯费用明细（跨阶梯月份会拆成多行共享 `yrMonth`，`totalAmount`/`totalChrgSum` 为月汇总，`billAmount`/`price`/`chrgSum` 为分档明细） | **已实测生效并已集成** |

#### 微信抓包发现：旧版 `/vcc-wx/nb/*` 与新版 `/nv1/vcc-cbs/gasConsumption/*` 对比

通过 Reqable 抓包微信点击「NB表气量分析」确认，菜单实际跳转到旧版服务端渲染系统 `/vcc-wx/nb/toAnalysis`：

- **认证差异**：`/vcc-wx/*` 走独立的旧版 v1 WeChat OAuth（`client_id=VCC_OAUTH_<appid>`）并依赖短期 `JSESSIONID` / `__web_ticket_v2_` Cookie，**无 `refresh_token` 机制**；实测无法直接用当前 H5 `Bearer access_token`（Header、query 或 `/vcc-oauth/oauth/authorize?...&accessToken=`）换取会话。
- **旧版独有接口与字段**：
  - `GET /vcc-wx/nb/bindSubs?orgId=...`（NB 表户号列表）
  - `GET /vcc-wx/nb/nbUserExpand?orgId=...&subsCode=...` → 返回表号 `resId`、阀门开关 `valueStatus`（`开`/`关`）、阀门锁定 `valueLockStatus`、电池电量 `batteryPercent`（如 `88%`）、异常状态 `alaramInfo`
  - `GET /vcc-wx/nb/nbUserBills?orgId=...&subsCode=...&actType=day|month` → 返回近 30 天/月用气列表 `nbBillsList`（仅至昨日，无读数与单价）及 `nbPreSaving`
- **选型结论**：
  - 集成主路径优先采用**新版 `/nv1/vcc-cbs/gasConsumption/*`**（直接复用现有 Bearer Token + 30 分钟 `refresh_token` 保活，免额外扫码、日用量可达 90 天且含当日实时值/起止表数/单价，并已落地到 `nb_meter.py` 与 `sensor.py`）。
  - 阀门开关与电池电量（`nbUserExpand`）目前仅存在于旧版 `vcc-wx` Cookie 体系中，暂不引入以防 Cookie 频繁失效破坏无人值守体验。

#### `queryNbuserRecordreport` 杭州实测结果（2026-12-20）

- 90 天窗口（`beginTime` 至当日）与 30 天窗口均返回 `HTTP 200`、`resultCode: "0"`，分别返回 90 条 / 30 条完整记录。
- `datas` 为按 `reportDate` **倒序**排列的对象数组，每条包含 5 个字段（均为字符串，解析时需转数值）：
  ```json
  {
    "reportDate": "YYYY-MM-DD",
    "beginReading": "1000",
    "endReading": "1015",
    "gasVolume": "15",
    "price": "3.72"
  }
  ```
- 结论：字段名与 `suzhou_towngas` 的 `normalize_daily_usage_rows` 完全一致，可直接接入每日用气量传感器与最近 90 天 `historyDailyUsage` 图表属性；建议低频刷新（如每 6 小时）并持久化最近 365 天，对不支持该接口的地区自动降级不报错。

---

## 3. 多地区支持方案与 `clientid` 规则

### 3.1 `clientid` 生成规律与全量验证结论

结合 `/org/orgList?clientid=pe92a8wechatWJ0105`（154 家）与港华官网接口（122 站点、50 个唯一 `clientid`），共对 **156** 个候选 `clientid` 执行 `/conf/env` 实测校验：

1. **核心拼接规则**：
   ```python
   client_id = f"pe92a8wechat{org_code.replace('_', '')}"
   ```
   - 直接无下划线 `orgCode` 通过：**29 家**（如 `YH0105`、`SU0105`、`WJ0105`、`TZ0105`、`XZ0105`、`MA0105`、`ZS0105` 等）。
   - 去除 `orgCode` 中下划线 `_` 后通过：**91 家**（如 `10425_BX0105` → `pe92a8wechat10425BX0105`、`11107_CX0105` → `pe92a8wechat11107CX0105`、`11001_TX0105` → `pe92a8wechat11001TX0105`）。
   - **禁止截断前缀**：例如 `11301_DY0105`（广州东永）、`8_PX0105`（蓬溪）、`10424_YX0105`（阳信）若截断前缀会分别撞码到大邑（`DY0105`）、沛县（`PX0105`）、宜兴（`YX0105`）。
2. **特殊前缀公司**：
   - 青岛中即港华（`JM0105`）：官方移动端 `clientid` 为 `pc22ec4wechatJM0105`（`/conf/env` 通过，`appid=wx4ebf51b27a3bf5f3`）。
   - 合计 **121 家独立微信渠道**（29 + 91 + 1）全部验证通过，且**无一例外共用** `https://weixin.towngasvcc.com`（`apiHost` / `oauthHost` / `webUiHost` 完全一致，仅 `appid` 与 `clientName` 不同）。
3. **需过滤的非微信/老旧入口**：
   - `comh5ghmqj`（官网 38 家站点填了此默认入口）：`/conf/env` 返回 `channelType: "comh5"`、`appid: null`（港华名气家统一 H5），**不可用于微信公众号 OAuth**。其中多数公司的真实微信 `clientid` 可通过 `WJ0105` 的 `orgCode` 去下划线规则获得。
   - 极少数站点（湖州、绵竹）官网链接为旧式 `/vcc-wx/gasAirlines/gasServiceBak?wx_appid=...`，但通过去下划线规则已验证其对应 `pe92a8wechat11003HZ0105`、`pe92a8wechat11116MZ0105` 有效。
4. **未命中的 34 家公司**：多为挂在母公司下的分公司/子公司（如 `WF0116`、`WI0106`、`11212_YO0105` 等）或非独立港华体系公司（如佛燃能源、杭燃等）；子公司用户可通过母公司授权 + `/org/childOrgList` 自动发现户号。

### 3.2 多地区 Config Flow 设计

1. **Step 1 — 选择燃气公司（支持搜索/下拉 + 自定义 `clientid`）**：
   - 动态拉取 `/org/orgList?clientid=pe92a8wechatWJ0105` 与官网 `site/type/site/list` 并按规则合并候选公司列表（优先采用官网明确的特殊 `clientid`，其余使用 `pe92a8wechat{orgCode.replace('_', '')}`，过滤 `comh5ghmqj`）；动态请求失败时回退内置常用地区静态列表（默认杭州 `YH0105`）。
   - 提供「自定义 `clientid`」选项兜底，便于用户直接粘贴公众号营业厅 URL 中的 `clientid`。
   - 提交后立即调用 `/conf/env?clientid=<cid>` 与 `/org/orgList?clientid=<cid>` 实时校验：
     - 确认 `channelType == "wechat"` 且存在 `appid`；
     - 持久化 `client_id`、`org_id`、`org_code`、`api_host`、`oauth_host`（动态尊重 `/conf/env` 返回值，即使未来有地区拆域名也能自动兼容）。
2. **Step 2 — 微信扫码授权**：
   - 使用选定公司的 `oauth_host` 与 `client_id` 生成二维码，并提示用户除手机扫码外，也可将授权链接发至微信「文件传输助手」在桌面微信内置浏览器中打开并复制跳转链接。
3. **Step 3 — 自动发现户号（支持母/子公司合并）**：
   - 兑换 token 后，先调 `/org/childOrgList?orgId=<org_id>` 收集母公司与全部子公司 `orgId` 列表，再逐一调用 `/usersubs/queryBindList`，汇总去重后通过下拉列表供用户点选。
   - 若自动发现为空或接口异常，平滑降级到手动填写 `subsId` + `subsCode`。
4. **Reauth 复用**：
   - 持久化在 `entry.data` 中的 `client_id` / `org_id` / `org_code` 在触发重新认证时自动复用，并优先按既有 `subs_id` / `subs_code` 自动匹配户号。

---

## 4. 微信授权体验调研（`YYB-Go-Enhanced` 评估）

对 [`525815266/YYB-Go-Enhanced`](https://github.com/525815266/YYB-Go-Enhanced)（v0.3.28）完成代码级只读评估，结论如下：

### 4.1 技术可行性
- 该项目通过逆向腾讯系客户端（应用宝 / 电脑管家 / QQ 浏览器等）的微信 ILink/MMTLS 私有协议，已正式支持公众号 H5 OAuth 自动取 `code`（主路径 `Cmd 1254 /cgi-bin/mmbiz-bin/oauth_authorize`，被拒 `-12028` 时回退 `Cmd 5112 ilinkgeta8key`）。
- 端到端链路可行（需“微信 `code` → 港华 `authCode`”两跳）：
  1. HA 调用现有 `get_oauth_url()` 获取 `open.weixin.qq.com` 授权 URL（`scope=snsapi_base`，已确认符合其校验规则）。
  2. HA 调用 `POST <yyb_url>/wxapp/OAuthAuthorize`（传入 `{ref, app_id, url}`，Bearer 鉴权 `YYB_PROTOCOL_TOKEN`），取得微信 `code` 及拼好的 `redirect_url`。
  3. HA 用 `aiohttp`（`allow_redirects=False`）请求该 `redirect_url`，从港华 `302 Location` 提取 `authCode`。
  4. 调用现有 `exchange_token(auth_code)` 换取 `access_token` + `refresh_token`。

### 4.2 决策与定位
- **不作为默认方案，也不内嵌协议栈**：
  1. 需额外部署常驻容器并追更腾讯协议变动（如 `pcyyb_oauth` 升级导致的 403）。
  2. **无法保证免重扫**：该项目文档明确未验证 30 天持续保活，可能比港华现有 30 分钟 `refresh_token` 保活更易掉线。
  3. **账号风控与安全风险**：长期托管整号级微信私有协议会话，存在封控风险且凭证泄露影响整号（远大于仅存港华业务 token）。
- **可选扩展方向（低优先级）**：若后续考虑面向已长期运行 `YYB-Go-Enhanced` 的进阶用户，可仅以**默认留空的可选高级配置**（`yyb_url`、`yyb_protocol_token`、`yyb_account_ref`）接入，零额外 Python 依赖；运行期**仅在 `refresh_access_token()` 明确抛出 `AuthError` 时**尝试自动恢复一次，失败回退 HA 原生扫码 reauth。

---

## 5. 工程加固与架构改进清单

在扩展功能前/同步需要落地的底层加固项：

1. **Token 刷新并发锁**：在 `api.py` 增加 `asyncio.Lock`，避免独立保活定时器与 Coordinator 轮询同时触发 `refreshToken` 导致令牌轮换冲突。
2. **业务错误码自动刷新重试**：除 HTTP `401` 外，对返回体 `resultCode in {"20001", "40058"}` 也自动刷新 token 并重试一次请求。
3. **修复定时器卸载句柄累积**：将 `__init__.py` 中 `_schedule_token_refresh` 改为单取消句柄覆盖模式，避免每次定时重调度都向 `entry.async_on_unload` 追加回调。
4. **日志与诊断脱敏**：移除 `exchange_token` / `refresh_access_token` 的完整明文响应 debug 日志；新增 `diagnostics.py` 并脱敏 `access_token`、`refresh_token`、`subs_id`、`subs_code`、`org_id`。
5. **恢复标准 SSL 校验**：移除全局 `verify_ssl=False` 与 `ssl.CERT_NONE`。
6. **数据建模与分层降级**：
   - 拆分 `model.py`（纯数据标准化）与 `coordinator.py`（独立协调器，支持维护窗口 23:30–00:30 CST 跳过逻辑：仅有历史数据时跳过，冷启动首次允许尝试）。
   - 附属接口（`gasStepFee`、`queryHistoryFee`、`queryNbuserRecordreport`）失败时只记警告并保留缓存，**不阻塞主表读数更新**。
   - 使用 HA `Store` 持久化历史账单（最多 36 条）与每日用气（最多 365 天），并在 `async_remove_entry` 时清理对应存储文件。
7. **单元测试**：建立脱离 Home Assistant 运行时的纯单元测试（`tests/`），覆盖签名算法、`authCode` 提取、多地区 `clientid` 规则、账单/日用量去重合并、维护窗口判断与 token 刷新重试。

---

## 6. 分阶段迭代路线图

### Phase 1：多地区配置 + 自动选户号 + 稳定性加固
- [ ] 实现多地区选择（动态合并 `WJ0105` `orgList` + 官网站点列表 + 静态兜底 + 自定义 `clientid`）及 `/conf/env` 实时校验
- [ ] 实现授权后自动发现户号（`/org/childOrgList` + `/usersubs/queryBindList`），保留手动输入兜底
- [ ] Config Entry 迁移兼容（现有杭州配置自动补全默认 `client_id` / `org_code` / `org_id`，无缝升级）
- [ ] 落地 Token 并发锁、`20001/40058` 业务码重试、定时器单句柄清理、日志脱敏、恢复 SSL 校验
- [ ] 优化扫码步骤提示（补充桌面微信「文件传输助手」复制链接说明）

### Phase 2：核心新实体与能源页完善
- [ ] 从现有 `preCheck` 拆出独立传感器：**账户余额**（`CNY`）、**欠费金额**（`CNY`）
- [ ] 接入 `/charge/gasStepFee`：新增**当前阶梯气价**传感器（`CNY/m³`，可直接对接 HA 能源页燃气计费）
- [ ] 接入 `/charge/queryHistoryFee` + HA `Store` 持久化（36 条）：
  - 新增**最新账单**、**历史账单**、**上期燃气用量 / 费用 / 单价**
  - 新增**近一年 / 本年度燃气用量与费用汇总**（**注意**：按自然年与近 12 个月口径统计，兼容单月与双月抄表地区，不写死“近 6 期”）
  - 在燃气表读数传感器保留/提供兼容图表卡片的 `historyBills` 属性
- [ ] 保留既有 `button.py` 手动立即刷新按钮与刷新计划时间属性

### Phase 3：每日用气量、诊断与工程完善
- [x] 接入 `/gasConsumption/queryNbuserRecordreport`、`/gasConsumption/queryNbuserRecordYrmonth`、`/gasConsumption/queryNbuserUsedGas` + HA `Store` 持久化（365 天）
- [x] 新增**每日用气量**（含 90 天 `historyDailyUsage`）、**当前气价**、**上期月用气量**（含 12 个月 `historyMonthlyUsage` 与阶梯拆分）传感器及离线单元测试（`tests/test_nb_meter.py`）
- [ ] 新增 `diagnostics.py`、`icons.json` 与更完整的集成级单元测试套件
- [ ] 更新 `README.md`（补充多地区支持清单、能源页配置与 ApexCharts / Flex Table 卡片示例）
- [ ] （可选）评估是否新增默认关闭的 `YYB-Go-Enhanced` 外部自动取码配置项

---

## 7. 实施前待确认项

1. **仓库与品牌定位**：
   - 保持 `domain: "hztowngas"` 不变以确保现有 HACS 用户无缝升级，UI 显示名保持「港华燃气」，文档与描述升级为支持全国 120+ 家港华燃气公司（默认杭州）。
