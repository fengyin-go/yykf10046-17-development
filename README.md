# 案例归因台

本地文本分类模型根据标注案例判断问题归属类别，展示判断依据，并将低置信度预测交给人工复核。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 案例登记 | `case` | 案例 | 案例描述、收集渠道、收件日期 |
| 分类树 | `category` | 类别 | 类别名称、父级类别、判定说明 |
| 标注样本 | `annotation` | 标注样本 | 案例编号、标注类别、标注人员 |
| 模型版本 | `model` | 模型版本 | 版本号、训练日期、训练样本数 |
| 预测结果 | `prediction` | 预测结果 | 案例编号、预测类别、置信度 |
| 置信度规则 | `confidence` | 置信度规则 | 规则名称、最低阈值、适用类别 |
| 人工复核 | `review` | 人工复核 | 预测编号、复核人员、复核意见 |
| 纠错反馈 | `feedback` | 纠错反馈 | 预测编号、错误说明、正确类别 |
| 性能指标 | `metric` | 性能指标 | 指标名称、当前值、基线值 |
| 实体提取 | `entity` | 实体提取 | 案例编号、实体名称、实体类型 |
| 关键词映射 | `keyword` | 关键词映射 | 关键词、映射类别、权重系数 |
| 批量处理 | `batch` | 批量处理 | 任务名称、案例数量、开始时间 |
| 数据来源 | `source` | 数据来源 | 来源名称、来源类型、接入方式 |
| 导出报告 | `export` | 导出报告 | 报告名称、时间范围、包含类别 |
| 审计追踪 | `audit` | 审计追踪 | 操作时间、操作类型、操作人员 |
| 阈值配置 | `threshold` | 阈值配置 | 配置名称、阈值参数、生效范围 |
| 重训触发 | `retrain` | 重训触发 | 触发原因、触发时间、新增样本数 |
| 对比视图 | `comparison` | 对比视图 | 对比名称、版本A、版本B |
| 标签建议 | `tag` | 标签建议 | 案例编号、建议标签、关联案例 |
| 超时提醒 | `overdue` | 超时提醒 | 案例编号、超时时长、提醒次数 |

## 复核交换材料包（导出选定预测 → 凭单接续办理）

“导出报告”在通用 CSV 清单之外，新增了一条可接着办理的**复核交换链路**，前端入口为侧栏
「复核交换台」（`/exchange`，`frontend/src/views/ExchangeView.vue`），后端领域逻辑在
`backend/app/services/exchange.py` 与 `exchange_store.py`，路由在
`backend/app/routers/exchange.py`。

链路与业务规则：

1. **导出选定的一笔预测**：在「预测结果」行点击「导出交换材料包」（通用动作
   `POST /api/prediction/{id}/actions {"action":"导出交换材料包"}`），或在交换台选择预测后
   `POST /api/exchange/packages`。材料包在导出瞬间冻结，文件内保留**模型类别**、
   **模型版本**、**原文依据**（案例原文与依据片段）、**导出时解释**和一张
   **归因交换凭单**（编号 + 令牌，绑定材料包指定的那次预测）。
2. **原包查证与不可变重下**：材料文件是带 sha256 完整性哈希的 JSON，落库后不再修改；
   相同 `idempotency_key` 重试、或按预测重复导出/中断重取，都回到最早那份原包
   （响应 `reused=true`）。`GET /api/exchange/packages/{id}` 可重查导出时实际包含的解释；
   `GET /api/exchange/packages/{id}/material`（或 `/download`）重复下载字节一致；
   `POST /api/exchange/material/verify` 回传下载文件可校验哈希并与当前模型/类别/原文核对，
   `GET /api/exchange/packages/{id}/open` 等价。
3. **领取凭单与办理资格**：接收独立工作台 `POST /api/exchange/vouchers/{code}/claim`
   （也支持 `/pickup`、`/receive` 与 `/api/export/...`、`/api/review/exchange/...` 前缀）。
   领取生成 `CLM-...` 领取记录与 `QLF-...` 办理资格（绑定工作台、材料包、凭单、预测），
   并在「人工复核」模块录入一条带交换关联字段的凭单领取任务（状态待确认）。
   同一工作台重复领取幂等返回原资格；其他工作台不能转移领取。
4. **离线决定交回与冲突裁决**：工作台断线后联网 `POST /api/exchange/vouchers/{code}/decisions`
   （支持 `/return`、`/return-decision`，包级路径 `/packages/{id}/decisions`，
   以及一站式 `POST /api/exchange/consume`）。服务依次核对：提交目标预测与凭单身份一致
   （同案另一预测会返回 `IDENTITY_MISMATCH_SAME_CASE`，文案点名两个预测编号）；
   交回工作台就是实际领取者且材料哈希未变（`CLAIM_WORKBENCH_MISMATCH` /
   `VOUCHER_NOT_CLAIMED`）；同案/该预测若已有**生效复核**，迟到旧动作登记为
   `冲突拒收 / EFFECTIVE_REVIEW_EXISTS` 回执，**绝不改写首份生效结果**，领取资格仍可查询。
   无在先结果时（如另一仍可办理案件），决定正常办结：领取任务复核记录置为已确认、
   最终类别回写预测，凭单状态变 `已办结`。
5. **可核对的轨迹**：`GET /api/exchange/claims?workbench_id=`、
   `GET /api/exchange/claims/{id}` 查实际取得的办理资格；`GET /api/exchange/decisions`
   查全部交回回执；`GET /api/exchange/packages/{id}` 聚合包内凭单、领取、决定与事件；
   `GET /api/exchange/overview` 给计数看板。所有规则错误以 HTTP 200 +
   `{ok:false, code, message}` 返回（与既有动作接口约定一致），资源不存在为 404。

示例种子数据（`app/seed.py`，首次启动写入 `runtime/workbench.sqlite3`）：

| 编码 | 含义 |
| --- | --- |
| `CASE-S11-A` / 预测 `PRED-S11-A1`（物流延误-丢件赔付，v2.4.1） | 冲突场景：导出包 `PKG-...` 后领取断线，另一专员先完成生效更正，迟到交回被拒 |
| 同案预测 `PRED-S11-A2`（物流延误-派送异常） | 凭单跨预测使用的身份不一致核对目标 |
| `CASE-S11-B` / 预测 `PRED-S11-B1`（账单费用-充值到账异常） | 回包丢失后重下原材料，在另一仍可办理案件上凭单正常接续 |

仓库内附端到端场景脚本 `tools/s11_scenario_check.py`（stdlib，需先启动后端）：
`python3 -I tools/s11_scenario_check.py`，覆盖上述全部节拍。

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
