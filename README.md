# 港华燃气（Towngas）

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://hacs.xyz/)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

港华燃气 Home Assistant 自定义集成 —— 支持全国 **120+ 家**港华燃气微信渠道，自动发现绑定户号，获取表计读数、余额、账单、阶梯气价与 NB 每日用气量，无缝对接 HA 能源仪表盘。

> 本集成依赖港华燃气微信公众号 H5 接口（为兼容现有 HACS 用户无缝升级，仓库名与集成域名 `hztowngas` 保持不变）。使用前请先在微信中关注您当地的港华燃气公众号并完成户号绑定。

## 功能亮点

- **全国 120+ 家港华公司**：动态合并全国微信渠道列表（覆盖苏州、吴江、杭州、泰州、徐州、马鞍山、中山、清远、宜兴、丹阳、安庆、铜陵、潍坊、青岛中即等 120+ 家公司），并支持填写自定义 `clientid` 兜底
- **户号自动发现**：扫码授权后自动查询母公司与子公司（`childOrgList`）下已绑定户号并下拉点选；仅在自动发现失败时降级到手动填写
- **完整传感器套件（15 个传感器 + 1 个刷新按钮）**：覆盖读数、余额、欠费、账单、阶梯气价、上期/近一年/本年度汇总以及 NB 燃气表每日/月度用气
- **HA 能源仪表盘直连**：燃气表读数（`m³`）+ 当前气价（`CNY/m³`），直接统计用气量与预估费用
- **本地持久化（`Store`）**：自动缓存历史账单（最多 36 条）与 NB 每日用气记录（最多 365 天），重启不丢数据，删除集成时自动清理
- **Token 自动刷新 & 并发保护**：独立定时器保活 `refreshToken`，支持业务过期码自动重试，彻底失效时触发 reauth 流程
- **维护期自动跳过**：每日 23:30–00:30 CST 维护窗口内（已有缓存数据时）不发起数据请求，传感器保持上次读数
- **优雅降级**：附属接口（阶梯气价、历史账单、NB 表统计等）不支持或短暂异常时仅记录警告并保留缓存，不阻塞主表读数更新

## 面板效果演示

结合 `ApexCharts Card` 与 HA 原生 `Markdown` 卡片，可直接展示 **近 30 / 90 天 NB 每日用气与预估费用趋势** 以及 **近 12 期历史账单图表与明细表**：

| 每日用气与 90 天趋势 | 近 12 期历史账单与明细表 |
| :---: | :---: |
| ![近 30 天与 90 天每日用气趋势](docs/images/dashboard-daily-usage.png) | ![近 12 期历史账单与明细表](docs/images/dashboard-bills.png) |

## 安装

### 方式一：HACS 安装（推荐）

1. 打开 HACS → 右上角 ⋮ → 自定义存储库（Custom repositories）
2. 填入仓库地址，类别选择 **Integration**：
   ```
   https://github.com/palafin02back/hztowngas
   ```
3. 回到 HACS 首页搜索「港华燃气」并下载
4. 重启 Home Assistant

### 方式二：手动安装

1. 在 [Releases](https://github.com/palafin02back/hztowngas/releases) 页面下载最新的 `hztowngas.zip`
2. 解压后将 `hztowngas/` 目录放入 HA 的 `config/custom_components/` 下
3. 重启 Home Assistant
4. 进入 **设置 → 设备与服务 → 添加集成**，搜索「港华燃气」

## 配置流程（自动发现户号）

1. **设置 → 设备与服务 → 添加集成**，搜索「港华燃气」
2. **第一步 — 选择燃气公司**：
   - 在下拉列表中选择您所在的港华燃气公司
   - 若未找到对应公司，可选择「自定义 clientid」并在下方填入微信公众号营业厅 URL 中的 `clientid`
   - 提交后集成会实时校验是否为有效的微信公众号渠道（通用 H5 入口如 `comh5ghmqj` 会被自动拦截）
3. **第二步 — 微信授权**：
   - 方式 A：使用**手机微信**扫描页面二维码并确认授权
   - 方式 B：将页面展示的**授权链接发送到微信「文件传输助手」**，在桌面版微信内置浏览器中打开并完成授权，然后直接复制跳转页面的完整 URL
4. **第三步 — 输入 `authCode`**：
   - 将授权跳转地址中的 `authCode`（或完整跳转 URL）粘贴到输入框
5. **第四步 — 选择户号**：
   - 集成会自动发现您微信下绑定的户号（含母/子公司），直接从下拉列表选择即可
   - 可按需调整数据刷新间隔（默认 `21600` 秒 / 6 小时）和 Token 刷新间隔（默认 `1800` 秒 / 30 分钟）
   - 仅当自动发现为空或接口异常时，才会进入手动填写 `subsId` / `subsCode` 的兜底页面

> **多户号支持**：重复上述步骤再次添加集成，选择其他户号即可。每个户号创建独立的设备与实体，重复添加同一户号时会提示「该户号已添加」。

<details>
<summary>兜底：手动获取 subsId / subsCode（仅自动发现失败时需要）</summary>

1. 使用浏览器打开并登录：
   ```
   https://www.towngasvcc.com/?login=true
   ```
2. 登录成功后在同一浏览器访问：
   ```
   https://www.towngasvcc.com/user/querySubsList
   ```
3. 从返回的 JSON 中提取目标燃气表的 `subsId` 和 `subsCode` 填入手动配置页。

</details>

## 实体说明

每个户号对应一台设备，包含以下 **15 个传感器**和 **1 个手动刷新按钮**：

| 实体 | 翻译键 | 类型 | 单位 | 说明 |
| --- | --- | --- | --- | --- |
| 燃气表读数 | `gas_meter_reading` | 传感器 | m³ | 累计用气量（`TOTAL_INCREASING`），含 `historyBills`（近 12 期）及刷新计划时间属性 |
| 每日用气量 | `nb_daily_gas_usage` | 传感器 | m³ | NB 燃气表每日用气量，含近 90 天 `historyDailyUsage`（每条含 `estimated_cost_cny` 预估费用）及 `yesterday_usage_m3`/`yesterday_cost_cny`、`recent_7d_usage_m3`/`recent_7d_cost_cny`、`recent_30d_usage_m3`/`recent_30d_cost_cny`、`current_month_usage_m3`/`current_month_cost_cny`、`daily_summary` |
| 当前气价 | `nb_current_gas_price` | 传感器 | CNY/m³ | 当前阶梯气价（优先取 `gasStepFee`，缺失时回退 NB 表当日单价），含 `stepName`、`buyamount`、`stepList`、`currentStep` |
| 上期月用气量 | `nb_monthly_gas_usage` | 传感器 | m³ | NB 燃气表最近月度用气量，含近 12 个月 `historyMonthlyUsage` 与阶梯明细 |
| 账户余额 | `account_balance` | 传感器 | CNY | 账户预存可用余额 |
| 欠费金额 | `arrears` | 传感器 | CNY | 当前未结清总欠费金额 |
| 最新账单 | `latest_bill` | 传感器 | CNY | 最近一期账单金额 |
| 历史账单 | `bill_history` | 传感器 | — | 状态为最近账期（如 `2026-11`），属性含 `latest_billing_month`、`bill_count`、`summary`（近 12 期文本汇总）及结构化 `bills` 列表 |
| 上期燃气用量 | `previous_gas_usage` | 传感器 | m³ | 上一期燃气账单用气量 |
| 上期燃气费用 | `previous_gas_cost` | 传感器 | CNY | 上一期燃气账单费用 |
| 上期燃气单价 | `previous_gas_unit_price` | 传感器 | CNY/m³ | 上一期燃气账单单价 |
| 近一年燃气用量 | `recent_year_gas_usage` | 传感器 | m³ | 近 12 个自然月燃气用量汇总（兼容单月与双月抄表地区） |
| 近一年燃气费用 | `recent_year_gas_cost` | 传感器 | CNY | 近 12 个自然月燃气费用汇总 |
| 本年度燃气用量 | `current_year_gas_usage` | 传感器 | m³ | 当前自然年累计燃气用量汇总 |
| 本年度燃气费用 | `current_year_gas_cost` | 传感器 | CNY | 当前自然年累计燃气费用汇总 |
| 立即刷新 | `refresh_data` | 按钮 | — | 手动触发一次数据更新，无需等待定时轮询 |

> 燃气表读数实体还包含 `next_data_refresh` / `next_data_refresh_in`、`next_token_refresh` / `next_token_refresh_in` 等调度状态属性；旧版用户升级后原有实体 `unique_id` 保持 100% 兼容。

## 能源仪表盘配置

1. 打开 **设置 → 仪表盘 → 能源（Energy）**
2. 在 **燃气消耗（Gas consumption）** 中点击 **添加燃气源**
3. **燃气消耗实体**选择：`燃气表读数`（`gas_meter_reading`）
4. **费用跟踪**选择「使用包含当前价格的实体」，选择：`当前气价`（`nb_current_gas_price`）

## 本地持久化与维护窗口

- **本地持久化（`Store`）**：集成使用 Home Assistant 内置 `Store` 自动保存历史账单（`hztowngas.<entry_id>_bills`，最多 **36 条**）和 NB 每日用气记录（`hztowngas.<entry_id>_nb_daily_usage`，最多 **365 天**）。删除集成条目时会自动清理对应缓存文件。
- **维护窗口**：每日 **23:30–00:30 CST** 为港华燃气系统维护时段。已有历史数据时集成自动跳过数据请求并保留上次读数（冷启动首次加载仍允许尝试）；Token 刷新不受维护窗口影响。
- **诊断下载**：支持在设备页下载脱敏诊断信息（自动隐藏 `access_token`、`refresh_token`、`subs_id`、`subs_code`、`org_id`）。

## ApexCharts 卡片示例

如已安装 [ApexCharts Card](https://github.com/RomRider/apexcharts-card)，可直接读取 `historyDailyUsage` 或 `historyBills` 属性绘制用气趋势图：

### 每日用气量与预估费用（读取 `historyDailyUsage`）

每条 `historyDailyUsage` 记录除用气量（`gas_usage_m3`）外已预计算 `estimated_cost_cny`（当日预估费用），也可直接使用汇总属性（`yesterday_usage_m3`/`yesterday_cost_cny`、`recent_7d_usage_m3`/`recent_7d_cost_cny`、`recent_30d_usage_m3`/`recent_30d_cost_cny`、`current_month_usage_m3`/`current_month_cost_cny`、`daily_summary`）。

```yaml
type: custom:apexcharts-card
header:
  show: true
  title: 近 30 天每日用气与预估费用
graph_span: 30d
span:
  end: day
yaxis:
  - id: gas
    min: 0
    decimals: 2
    apex_config: { title: { text: m³ } }
  - id: cost
    min: 0
    opposite: true
    decimals: 2
    apex_config: { title: { text: 元 } }
series:
  - entity: sensor.gang_hua_ran_qi_mei_ri_yong_qi_liang # 替换为你的实体 ID
    name: 每日用气量
    type: column
    unit: m³
    yaxis_id: gas
    extend_to: false
    data_generator: |
      return (entity.attributes.historyDailyUsage || [])
        .slice(-30)
        .map((r) => [new Date(r.date + 'T00:00:00+08:00').getTime(), Number(r.gas_usage_m3 ?? 0)]);
  - entity: sensor.gang_hua_ran_qi_mei_ri_yong_qi_liang # 替换为你的实体 ID
    name: 每日预估花费
    type: line
    unit: 元
    yaxis_id: cost
    curve: smooth
    extend_to: false
    data_generator: |
      return (entity.attributes.historyDailyUsage || [])
        .slice(-30)
        .map((r) => [new Date(r.date + 'T00:00:00+08:00').getTime(), Number(r.estimated_cost_cny ?? 0)]);
```

### 历史账单明细表（Markdown，读取 `bill_history.bills`）

使用 `{%- ... -%}` 去除 Jinja2 多余空行，确保表头与数据行连续渲染为标准表格；均价列优先取 `weighted_average_price_cny_per_m3`（跨阶梯月份更准确）：

```yaml
type: markdown
content: |
  {%- set bills = state_attr('sensor.gang_hua_ran_qi_li_shi_zhang_dan', 'bills') or [] -%}
  | 账期 | 用气 (m³) | 金额 (¥) | 均价 | 状态 |
  | :--- | ---: | ---: | ---: | :---: |
  {% for b in bills[:12] -%}
  {%- set ym = (b.yrMonth | string) -%}
  {%- set label = ym[:4] ~ '-' ~ ym[4:6] if ym|length == 6 else ym -%}
  {%- set price = b.weighted_average_price_cny_per_m3 if b.weighted_average_price_cny_per_m3 is not none else b.unit_price_cny_per_m3 -%}
  | {{ label }} | {{ '%.1f'|format(b.gas_usage_m3) if b.gas_usage_m3 is not none else '—' }} | {{ '%.2f'|format(b.amount) if b.amount is not none else '—' }} | {{ '%.2f'|format(price) if price is not none else '—' }} | {{ b.state_name or b.status or '—' }} |
  {% endfor -%}
```

### 历史账单用量（读取 `historyBills`）

```yaml
type: custom:apexcharts-card
header:
  show: true
  title: 历史账单用气量
graph_span: 365d
span:
  end: month
series:
  - entity: sensor.gang_hua_ran_qi_ran_qi_biao_du_shu # 替换为你的实体 ID
    name: 账单用气量
    type: column
    unit: m³
    data_generator: |
      return (entity.attributes.historyBills || [])
        .filter((item) => item.feetype === 'G' || !item.feetype)
        .map((item) => {
          const ym = String(item.yrMonth || '');
          const ts = ym.length === 6 ? new Date(`${ym.slice(0, 4)}-${ym.slice(4, 6)}-01`).getTime() : NaN;
          return [ts, Number(item.amount || 0)];
        })
        .filter(([ts]) => !Number.isNaN(ts));
```

## 注意事项

- 授权走微信公众号 OAuth，请在手机微信扫码，或通过微信「文件传输助手」在桌面版微信内打开授权链接（普通外部浏览器会被微信拦截）
- 并非所有地区/表型都支持 NB 每日用气或阶梯气价接口，不支持的接口会自动降级并保留主表读数与账单功能
- 如 `refreshToken` 彻底失效，集成会自动触发 HA 重新认证流程，重新授权即可恢复

## 免责声明

本项目为个人业余项目，与港华燃气及其各地关联公司无任何隶属或授权关系。所有接口均基于微信公众号/H5 页面的公开行为整理，仅供个人家庭能源监控使用，请勿用于任何商业用途。如官方接口发生变动导致集成失效，本项目不承担任何责任。

## License

本项目基于 [MIT License](LICENSE) 发布。
