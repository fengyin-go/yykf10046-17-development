<template>
  <section class="page exchange-page" data-testid="exchange-view">
    <header class="page-head">
      <div>
        <h2>复核交换台</h2>
        <p class="page-desc">
          对选定的一笔预测导出复核交换材料包：材料冻结模型类别、原文依据、导出解释与归因交换凭单；
          接收独立工作台领取凭单取得办理资格，联网交回离线决定时核对真实领取材料与已有生效结果。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn" data-testid="exchange-reload" type="button" @click="loadAll">刷新工作台</button>
        <RouterLink class="btn primary" data-testid="exchange-goto-export" to="/export">前往导出报告</RouterLink>
      </div>
    </header>

    <div class="stat-row" data-testid="exchange-stats">
      <article class="stat-card"><span class="stat-label">交换材料包</span><strong class="stat-value">{{ counts.packages }}</strong></article>
      <article class="stat-card"><span class="stat-label">归因交换凭单</span><strong class="stat-value">{{ counts.vouchers }}</strong></article>
      <article class="stat-card"><span class="stat-label">凭单领取/资格</span><strong class="stat-value">{{ counts.claims }}</strong></article>
      <article class="stat-card"><span class="stat-label">正常接续办结</span><strong class="stat-value ok">{{ counts.accepted }}</strong></article>
      <article class="stat-card"><span class="stat-label">冲突拒收回执</span><strong class="stat-value bad">{{ counts.rejected }}</strong></article>
    </div>

    <!-- 1. 导出选定预测的材料包 -->
    <section class="panel" data-testid="exchange-create-panel">
      <h3 class="panel-title">① 导出选定预测的复核交换材料包</h3>
      <form class="ex-form" @submit.prevent="submitCreate">
        <label class="ex-field grow">
          <span>选定预测（记录 id / 预测登记编号）</span>
          <select v-model="selectedPrediction" data-testid="exchange-prediction-select">
            <option value="">请选择一笔预测…</option>
            <option v-for="p in predictions" :key="String(p.id)" :value="String(p.id)">
              #{{ p.id }} · {{ p['登记编号'] }} · 案例 {{ p['案例编号'] }} · {{ p['预测类别'] }} · {{ p['模型版本'] }}
            </option>
          </select>
        </label>
        <label class="ex-field">
          <span>导出专员</span>
          <input v-model="operator" data-testid="exchange-operator" placeholder="导出专员" />
        </label>
        <label class="ex-field">
          <span>幂等键（中断重取可复用）</span>
          <input v-model="idempotencyKey" data-testid="exchange-idempotency-key" placeholder="可选，如 exp-a-001" />
        </label>
        <button class="btn primary" data-testid="exchange-create-package" type="submit" :disabled="busy === 'create'">
          {{ busy === 'create' ? '打包中…' : '导出交换材料包' }}
        </button>
      </form>
      <p class="hint">同一预测重复导出或导出中断后重取，都会回到最早那份原始材料包；材料文件哈希可校验、重复下载字节一致。</p>
      <div
        v-if="createNotice"
        class="notice"
        :class="createNotice?.ok ? 'notice-ok' : 'notice-error'"
        :role="createNotice?.ok ? undefined : 'alert'"
        data-testid="exchange-create-notice"
      >{{ createNotice.message }}</div>
    </section>

    <!-- 2. 材料包列表 -->
    <section class="panel">
      <h3 class="panel-title">② 已发出的材料包（可重查导出时实际包含的解释）</h3>
      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th>材料包编号</th><th>指定预测</th><th>案例</th><th>模型版本</th><th>模型类别</th>
              <th>凭单状态</th><th>领取</th><th>导出时间</th><th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="p in packages" :key="p.package_id" :data-testid="`exchange-package-row-${p.package_id}`">
              <td class="mono">{{ p.package_id }}</td>
              <td class="mono">{{ p.prediction_code }}</td>
              <td class="mono">{{ p.case_code || '—' }}</td>
              <td>{{ p.model_version || '—' }}</td>
              <td>{{ p.category || '—' }}</td>
              <td><span class="badge" :class="voucherBadgeClass(p.voucher?.status)">{{ p.voucher?.status || '未签发' }}</span></td>
              <td>{{ (p.claims || []).length }}</td>
              <td class="nowrap">{{ p.created_at }}</td>
              <td class="row-actions">
                <button class="link" :data-testid="`exchange-open-${p.package_id}`" type="button" @click="openPackage(p)">打开核对</button>
                <button class="link" :data-testid="`exchange-detail-${p.package_id}`" type="button" @click="openPackage(p)">详情/解释</button>
                <button class="link" :data-testid="`exchange-download-${p.package_id}`" type="button" @click="downloadPackage(p)">下载材料文件</button>
              </td>
            </tr>
            <tr v-if="!packages.length">
              <td colspan="9" class="empty-state">还没有交换材料包，请先在上方选定一笔预测导出</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- 3. 材料包打开核对详情 -->
    <section v-if="detail" class="panel detail-panel" data-testid="exchange-detail-panel">
      <div class="panel-head-row">
        <h3 class="panel-title">③ 打开材料 {{ detail.package_id }} 的核对结果</h3>
        <button class="btn ghost" data-testid="exchange-detail-close" type="button" @click="closeDetail">关闭</button>
      </div>

      <div class="verify-banner" :class="verifyConsistent ? 'ok' : 'bad'" data-testid="exchange-verify-result">
        <template v-if="verifyInfo">
          完整性校验：{{ verifyInfo.verified ? '通过' : '未通过' }}；
          与当前预测/模型/案例核对：{{ verifyConsistent ? '模型版本、类别、原文全部一致' : '存在不一致项' }}；
          文件哈希 {{ shortHash(detail.file_sha256) }}
        </template>
        <template v-else>正在核对…</template>
      </div>

      <div class="detail-grid">
        <div class="kv-block">
          <h4>导出时冻结的身份内容</h4>
          <dl class="kv">
            <dt>材料包编号</dt><dd class="mono">{{ detail.package_id }}</dd>
            <dt>导出时间 / 专员</dt><dd>{{ detail.created_at }} / {{ detail.operator }}</dd>
            <dt>指定预测</dt><dd class="mono">{{ detail.prediction_code }}</dd>
            <dt>所属案例</dt><dd class="mono">{{ detail.case_code }}</dd>
            <dt>模型版本</dt><dd>{{ frozen.selected?.['模型版本'] || detail.model_version }}</dd>
            <dt>模型类别</dt><dd>{{ frozen.selected?.['模型类别'] || detail.category }}</dd>
            <dt>预测置信度</dt><dd>{{ frozen.selected?.['预测置信度'] ?? '—' }}</dd>
            <dt>内容哈希</dt><dd class="mono small">{{ detail.content_sha256 }}</dd>
            <dt>文件哈希</dt><dd class="mono small">{{ detail.file_sha256 }}</dd>
          </dl>
        </div>
        <div class="kv-block">
          <h4>原文依据（导出时实际包含）</h4>
          <blockquote class="original-text" data-testid="exchange-original-text">{{ frozen.evidence?.['原文'] || '—' }}</blockquote>
          <p class="hint">来源：{{ frozen.evidence?.['原文来源'] || '—' }}</p>
          <div class="tag-row">
            <span v-for="frag in frozen.evidence?.['依据片段'] || []" :key="frag" class="tag">{{ frag }}</span>
          </div>
          <h4>模型类别判定解释</h4>
          <p class="explanation-text" data-testid="exchange-export-explanation">{{ frozen.explanation || '—' }}</p>
        </div>
      </div>

      <div v-if="crossFields.length" class="table-scroll">
        <table class="data-table">
          <thead><tr><th>核对项</th><th>打包时（冻结）</th><th>当前实际记录</th><th>结论</th></tr></thead>
          <tbody>
            <tr v-for="f in crossFields" :key="f['核对项']" :data-testid="`exchange-cross-${f['核对项']}`">
              <td>{{ f['核对项'] }}</td>
              <td class="wrap">{{ String(f['打包时'] ?? '—') }}</td>
              <td class="wrap">{{ String(f['当前实际'] ?? '—') }}</td>
              <td><span class="badge" :class="f['一致'] ? 'ok' : 'bad'">{{ f['一致'] ? '一致' : '不一致' }}</span></td>
            </tr>
          </tbody>
        </table>
      </div>

      <div class="detail-actions">
        <button class="btn primary" data-testid="exchange-detail-download" type="button" @click="downloadPackage(detail)">下载原始材料文件</button>
        <label class="btn upload-btn" data-testid="exchange-verify-file-label">
          回传下载的材料文件校验
          <input type="file" accept="application/json,.json" data-testid="exchange-verify-file" @change="onVerifyFile" />
        </label>
        <button class="btn" type="button" @click="prefillClaim(detail)">凭单填入领取表单</button>
        <button class="btn" type="button" @click="prefillDecision(detail)">凭单填入交回表单</button>
      </div>
      <div
        v-if="fileVerifyNotice"
        class="notice"
        :class="fileVerifyNotice.ok ? 'notice-ok' : 'notice-error'"
        :role="fileVerifyNotice.ok ? undefined : 'alert'"
        data-testid="exchange-file-verify-notice"
      >{{ fileVerifyNotice.message }}</div>

      <h4>包内凭单</h4>
      <div v-if="detail.voucher" class="voucher-card" data-testid="exchange-voucher-card">
        <div><span class="label">凭单编号：</span><code data-testid="exchange-voucher-code">{{ detail.voucher.voucher_code }}</code></div>
        <div><span class="label">状态：</span><span class="badge" :class="voucherBadgeClass(detail.voucher.status)">{{ detail.voucher.status }}</span></div>
        <div><span class="label">绑定预测：</span><code>{{ detail.voucher.prediction_code }}</code>　<span class="label">绑定案例：</span><code>{{ detail.voucher.case_code }}</code></div>
      </div>

      <h4>领取记录与办理资格</h4>
      <div class="table-scroll">
        <table class="data-table">
          <thead><tr><th>领取记录</th><th>工作台</th><th>资格编号</th><th>绑定预测</th><th>状态</th><th>领取时间</th></tr></thead>
          <tbody>
            <tr v-for="c in detail.claims || []" :key="c.claim_id">
              <td class="mono">{{ c.claim_id }}</td>
              <td>{{ c.workbench_name || c.workbench_id }}<br /><span class="mono small">{{ c.workbench_id }}</span></td>
              <td class="mono">{{ c.qualification?.['资格编号'] || '—' }}</td>
              <td class="mono">{{ c.prediction_code }}</td>
              <td><span class="badge" :class="claimBadgeClass(c.status)">{{ c.status }}{{ c.qualification?.['资格状态'] ? `（${c.qualification['资格状态']}）` : '' }}</span></td>
              <td class="nowrap">{{ c.claimed_at }}</td>
            </tr>
            <tr v-if="!(detail.claims || []).length"><td colspan="6" class="empty-state">凭单尚未被领取</td></tr>
          </tbody>
        </table>
      </div>

      <h4>交回决定轨迹</h4>
      <div class="table-scroll">
        <table class="data-table">
          <thead><tr><th>决定回执</th><th>工作台</th><th>目标预测</th><th>决定</th><th>结果</th><th>说明</th><th>时间</th></tr></thead>
          <tbody>
            <tr v-for="d in detail.decisions || []" :key="d.decision_id">
              <td class="mono">{{ d.decision_id }}</td>
              <td class="mono">{{ d.workbench_id || '—' }}</td>
              <td class="mono">{{ d.target_prediction_code }}</td>
              <td>{{ d.decision }}{{ d.final_category ? `：${d.final_category}` : '' }}</td>
              <td><span class="badge" :class="d.status === '已办结' ? 'ok' : 'bad'">{{ d.status }}{{ d.code ? ` / ${d.code}` : '' }}</span></td>
              <td class="wrap">{{ d.message }}</td>
              <td class="nowrap">{{ d.created_at }}</td>
            </tr>
            <tr v-if="!(detail.decisions || []).length"><td colspan="7" class="empty-state">尚无交回决定</td></tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- 4. 凭单领取 -->
    <section class="panel" data-testid="exchange-claim-panel">
      <h3 class="panel-title">④ 接收独立工作台领取归因交换凭单（领取任务录入人工复核）</h3>
      <form class="ex-form" @submit.prevent="submitClaim">
        <label class="ex-field grow">
          <span>凭单编号</span>
          <input v-model="claimForm.voucher" data-testid="exchange-claim-voucher" placeholder="VCH-…（材料包内可查）" />
        </label>
        <label class="ex-field">
          <span>接收工作台编号</span>
          <input v-model="claimForm.workbench" data-testid="exchange-workbench-id" placeholder="如 WB-INDEP-01" />
        </label>
        <label class="ex-field">
          <span>工作台名称（可选）</span>
          <input v-model="claimForm.workbenchName" data-testid="exchange-workbench-name" placeholder="如 独立接收工作台-甲" />
        </label>
        <label class="ex-field">
          <span>核对目标预测（可选）</span>
          <input v-model="claimForm.prediction" data-testid="exchange-claim-prediction" placeholder="预测 id 或编号；跨预测将报身份不一致" />
        </label>
        <button class="btn primary" data-testid="exchange-claim-submit" type="submit" :disabled="busy === 'claim'">
          {{ busy === 'claim' ? '领取中…' : '领取凭单 / 取得办理资格' }}
        </button>
      </form>
      <div
        v-if="claimNotice"
        class="notice"
        :class="claimNotice?.ok ? 'notice-ok' : 'notice-error'"
        :role="claimNotice?.ok ? undefined : 'alert'"
        data-testid="exchange-claim-notice"
      >{{ claimNotice.message }}</div>
      <div v-if="claimNotice?.ok && claimResult" class="qualification-box" data-testid="exchange-qualification">
        <h4>实际取得的办理资格</h4>
        <pre class="pre-json">{{ JSON.stringify(claimResult.qualification || claimResult.claim?.qualification || {}, null, 2) }}</pre>
        <p class="hint">领取任务已写入人工复核模块（复核记录 #{{ claimResult.review_id || claimResult.claim?.review_id || '—' }}），领取事实与资格在断线/冲突后仍可查询。</p>
      </div>
    </section>

    <!-- 5. 离线决定交回 -->
    <section class="panel" data-testid="exchange-decision-panel">
      <h3 class="panel-title">⑤ 接收工作台联网交回离线决定（核对真实领取材料与已有办结结果）</h3>
      <form class="ex-form" @submit.prevent="submitDecision">
        <label class="ex-field grow">
          <span>凭单编号</span>
          <input v-model="decisionForm.voucher" data-testid="exchange-decision-voucher" placeholder="VCH-…" />
        </label>
        <label class="ex-field">
          <span>交回工作台编号</span>
          <input v-model="decisionForm.workbench" data-testid="exchange-decision-workbench" placeholder="必须与领取工作台一致" />
        </label>
        <label class="ex-field">
          <span>决定类型</span>
          <select v-model="decisionForm.decision" data-testid="exchange-decision-type">
            <option value="维持">维持原类别</option>
            <option value="更正">更正类别</option>
          </select>
        </label>
        <label class="ex-field grow">
          <span>最终类别（更正时填写）</span>
          <input v-model="decisionForm.category" data-testid="exchange-decision-category" placeholder="如 物流延误-丢件赔付（生效更正）" />
        </label>
        <label class="ex-field grow-2">
          <span>复核意见 / 离线办结说明</span>
          <textarea v-model="decisionForm.opinion" rows="2" data-testid="exchange-decision-opinion" placeholder="离线期间作出的决定与依据"></textarea>
        </label>
        <label class="ex-field">
          <span>指定预测核对（可选）</span>
          <input v-model="decisionForm.prediction" data-testid="exchange-decision-prediction" placeholder="必须与材料包指定预测一致" />
        </label>
        <button class="btn primary" data-testid="exchange-decision-submit" type="submit" :disabled="busy === 'decision'">
          {{ busy === 'decision' ? '交回中…' : '交回离线决定' }}
        </button>
      </form>
      <div
        v-if="decisionNotice"
        class="notice"
        :class="decisionNotice?.ok ? 'notice-ok' : 'notice-error'"
        :role="decisionNotice?.ok ? undefined : 'alert'"
        data-testid="exchange-decision-notice"
      >{{ decisionNotice.message }}</div>
      <div v-if="decisionNotice && !decisionNotice.ok && decisionResult?.existing_review" class="conflict-box" data-testid="exchange-conflict-result">
        <h4>已保留的首份生效结果</h4>
        <dl class="kv">
          <dt>生效复核 #</dt><dd>{{ decisionResult.existing_review.id }}</dd>
          <dt>复核人员</dt><dd>{{ decisionResult.existing_review['复核人员'] }}</dd>
          <dt>最终类别</dt><dd>{{ decisionResult.existing_review['最终类别'] || '—' }}</dd>
          <dt>状态</dt><dd><span class="badge ok">{{ decisionResult.existing_review.status }}</span></dd>
        </dl>
        <p class="hint">旧包迟到动作已登记为冲突回执（{{ decisionResult.decision_id }}），不会改写该生效复核；下方领取资格仍可核对。</p>
      </div>
      <div v-if="decisionNotice?.ok && decisionResult?.review" class="success-box" data-testid="exchange-decision-success">
        已生成生效复核 #{{ decisionResult.review.id }}（{{ decisionResult.review.status }}），预测 {{ decisionResult.prediction_code }} 正常接续办结。
      </div>
    </section>

    <!-- 6. 领取资格 / 决定轨迹查询 -->
    <section class="panel">
      <h3 class="panel-title">⑥ 核对离线接收台实际取得的办理资格与全部交回轨迹</h3>
      <form class="ex-form" @submit.prevent="queryClaims">
        <label class="ex-field grow">
          <span>按工作台编号查询领取记录</span>
          <input v-model="claimQueryWorkbench" data-testid="exchange-claims-query-input" placeholder="如 WB-INDEP-01（留空查全部）" />
        </label>
        <button class="btn" data-testid="exchange-claims-query" type="submit">查询领取资格</button>
      </form>
      <div class="table-scroll">
        <table class="data-table">
          <thead><tr><th>领取记录</th><th>工作台</th><th>凭单</th><th>绑定预测</th><th>资格编号</th><th>资格状态</th><th>关联复核</th></tr></thead>
          <tbody>
            <tr v-for="c in claims" :key="c.claim_id" :data-testid="`exchange-claim-row-${c.claim_id}`">
              <td class="mono">{{ c.claim_id }}</td>
              <td>{{ c.workbench_name || c.workbench_id }}<br /><span class="mono small">{{ c.workbench_id }}</span></td>
              <td class="mono">{{ c.voucher_code }}</td>
              <td class="mono">{{ c.prediction_code }}</td>
              <td class="mono">{{ c.qualification?.['资格编号'] || '—' }}</td>
              <td><span class="badge" :class="claimBadgeClass(c.status)">{{ c.qualification?.['资格状态'] || c.status }}</span></td>
              <td>{{ c.review_id || '—' }}</td>
            </tr>
            <tr v-if="!claims.length"><td colspan="7" class="empty-state">暂无领取记录</td></tr>
          </tbody>
        </table>
      </div>
      <h4>全部交回决定</h4>
      <div class="table-scroll">
        <table class="data-table">
          <thead><tr><th>回执</th><th>凭单</th><th>工作台</th><th>目标预测</th><th>状态</th><th>代码</th><th>说明</th></tr></thead>
          <tbody>
            <tr v-for="d in decisions" :key="d.decision_id">
              <td class="mono">{{ d.decision_id }}</td>
              <td class="mono">{{ d.voucher_code }}</td>
              <td class="mono">{{ d.workbench_id || '—' }}</td>
              <td class="mono">{{ d.target_prediction_code }}</td>
              <td><span class="badge" :class="d.status === '已办结' ? 'ok' : 'bad'">{{ d.status }}</span></td>
              <td class="mono small">{{ d.code || '—' }}</td>
              <td class="wrap">{{ d.message }}</td>
            </tr>
            <tr v-if="!decisions.length"><td colspan="7" class="empty-state">暂无交回决定</td></tr>
          </tbody>
        </table>
      </div>
    </section>

    <footer class="page-foot">
      <span>复核交换材料包与主工作台共用同一后端数据；材料文件导出即冻结，重复下载仍是原始材料。</span>
      <span v-if="pageError" class="error-text" role="alert">{{ pageError }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { exchangeApi } from '@/api/exchange'
import { listEntries } from '@/api/backend-service'
import type { EntryRow } from '@/data/types'

type Notice = { ok: boolean; message: string } | null

const pageError = ref('')
const busy = ref('')

const overview = ref<Record<string, any> | null>(null)
const predictions = ref<EntryRow[]>([])
const packages = ref<Record<string, any>[]>([])
const claims = ref<Record<string, any>[]>([])
const decisions = ref<Record<string, any>[]>([])

const selectedPrediction = ref('')
const operator = ref('导出专员-林岚')
const idempotencyKey = ref('')
const createNotice = ref<Notice>(null)

const detail = ref<Record<string, any> | null>(null)
const verifyInfo = ref<Record<string, any> | null>(null)
const fileVerifyNotice = ref<Notice>(null)

const claimForm = ref({ voucher: '', workbench: 'WB-INDEP-01', workbenchName: '独立接收工作台-甲', prediction: '' })
const claimNotice = ref<Notice>(null)
const claimResult = ref<Record<string, any> | null>(null)
const claimQueryWorkbench = ref('')

const decisionForm = ref({
  voucher: '',
  workbench: 'WB-INDEP-01',
  decision: '维持',
  category: '',
  opinion: '',
  prediction: '',
})
const decisionNotice = ref<Notice>(null)
const decisionResult = ref<Record<string, any> | null>(null)

const counts = computed(() => overview.value?.counts || {
  packages: packages.value.length,
  vouchers: packages.value.reduce((n, p) => n + (p.voucher ? 1 : 0), 0),
  claims: claims.value.length,
  accepted: decisions.value.filter((d) => d.status === '已办结').length,
  rejected: decisions.value.filter((d) => d.status === '冲突拒收').length,
})

const frozen = computed(() => detail.value?.material || {})
const crossFields = computed(() => verifyInfo.value?.current_cross_check?.fields || verifyInfo.value?.verification?.current_cross_check?.fields || [])
const verifyConsistent = computed(() => {
  if (!verifyInfo.value) return false
  if (typeof verifyInfo.value.consistent === 'boolean') return verifyInfo.value.consistent
  const v = verifyInfo.value.verification
  return Boolean(v?.verified && v?.consistent)
})

function shortHash(hash?: string) {
  return hash ? `${String(hash).slice(0, 12)}…` : '—'
}

function voucherBadgeClass(status?: string) {
  if (status === '已办结') return 'ok'
  if (status === '已冲突拒收' || status === '已拒收') return 'bad'
  if (status === '已领取' || status === '已交回') return 'warn'
  return 'muted'
}

function claimBadgeClass(status?: string) {
  if (status === '已交回') return 'ok'
  if (status === '冲突拒收') return 'bad'
  return 'warn'
}

async function loadAll() {
  pageError.value = ''
  try {
    const [ov, predPage, pkgPage, claimPage, decPage] = await Promise.all([
      exchangeApi.overview(),
      listEntries('prediction', {}),
      exchangeApi.listPackages({ size: 100 }),
      exchangeApi.listClaims(),
      exchangeApi.listDecisions(),
    ])
    overview.value = ov
    predictions.value = predPage.items
    packages.value = pkgPage.items
    claims.value = claimPage.items
    decisions.value = decPage.items
  } catch (error) {
    pageError.value = error instanceof Error ? error.message : '交换台数据读取失败'
  }
}

async function submitCreate() {
  createNotice.value = null
  if (!selectedPrediction.value) {
    createNotice.value = { ok: false, message: '请先选择要导出的那一笔预测' }
    return
  }
  busy.value = 'create'
  try {
    const refValue: number | string = /^\d+$/.test(selectedPrediction.value)
      ? Number(selectedPrediction.value)
      : selectedPrediction.value
    const result = await exchangeApi.createPackage({
      prediction_id: refValue,
      operator: operator.value || undefined,
      idempotency_key: idempotencyKey.value || undefined,
    })
    if (!result.ok) {
      createNotice.value = { ok: false, message: result.message || '材料包导出失败' }
      return
    }
    const pid = result.package_id || result.package?.package_id
    const voucher = result.voucher?.voucher_code || result.material?.['归因交换凭单']?.['凭单编号']
    createNotice.value = {
      ok: true,
      message: result.message || `材料包 ${pid} 已生成，凭单 ${voucher || ''}`,
    }
    await loadAll()
    const pkg = packages.value.find((p) => p.package_id === pid)
    if (pkg) await openPackage(pkg)
  } catch (error) {
    createNotice.value = { ok: false, message: error instanceof Error ? error.message : '材料包导出失败' }
  } finally {
    busy.value = ''
  }
}

async function openPackage(p: Record<string, any>) {
  pageError.value = ''
  try {
    const result = await exchangeApi.openPackage(p.package_id)
    detail.value = result.package
    verifyInfo.value = result.verification || result
    fileVerifyNotice.value = null
  } catch (error) {
    pageError.value = error instanceof Error ? error.message : '材料包打开失败'
  }
}

function closeDetail() {
  detail.value = null
  verifyInfo.value = null
  fileVerifyNotice.value = null
}

async function downloadPackage(p: Record<string, any>) {
  try {
    await exchangeApi.downloadMaterial(p.package_id, p.material_name)
  } catch (error) {
    pageError.value = error instanceof Error ? error.message : '材料下载失败'
  } finally {
    await loadAll()
  }
}

async function onVerifyFile(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  fileVerifyNotice.value = null
  try {
    const text = await file.text()
    const material = JSON.parse(text)
    const result = await exchangeApi.verifyMaterial(material)
    verifyInfo.value = result
    fileVerifyNotice.value = {
      ok: Boolean(result.verified),
      message: result.verified
        ? `材料文件校验通过：${result.material_summary?.['模型版本']} / ${result.material_summary?.['模型类别']}，与原包哈希${result.original_material_identical ? '一致' : '比对见详情'}`
        : `材料校验未通过：${JSON.stringify(result.checks || {})}`,
    }
  } catch (error) {
    fileVerifyNotice.value = { ok: false, message: `材料文件无法解析或校验：${error instanceof Error ? error.message : error}` }
  } finally {
    input.value = ''
  }
}

function prefillClaim(p: Record<string, any>) {
  claimForm.value.voucher = p.voucher?.voucher_code || p.voucher_code || ''
  claimForm.value.prediction = ''
  claimNotice.value = null
}

function prefillDecision(p: Record<string, any>) {
  decisionForm.value.voucher = p.voucher?.voucher_code || p.voucher_code || ''
  decisionForm.value.workbench = p.claims?.[0]?.workbench_id || decisionForm.value.workbench
  decisionNotice.value = null
  decisionResult.value = null
}

async function submitClaim() {
  claimNotice.value = null
  claimResult.value = null
  if (!claimForm.value.voucher.trim() || !claimForm.value.workbench.trim()) {
    claimNotice.value = { ok: false, message: '请填写凭单编号与接收工作台编号' }
    return
  }
  busy.value = 'claim'
  try {
    const result = await exchangeApi.claimVoucher(claimForm.value.voucher.trim(), {
      workbench_id: claimForm.value.workbench.trim(),
      workbench_name: claimForm.value.workbenchName.trim() || undefined,
      prediction_id: claimForm.value.prediction.trim() || undefined,
    })
    claimResult.value = result
    claimNotice.value = { ok: Boolean(result.ok), message: result.message || (result.ok ? '领取成功' : '领取失败') }
    await loadAll()
  } catch (error) {
    claimNotice.value = { ok: false, message: error instanceof Error ? error.message : '凭单领取失败' }
  } finally {
    busy.value = ''
  }
}

async function submitDecision() {
  decisionNotice.value = null
  decisionResult.value = null
  if (!decisionForm.value.voucher.trim() || !decisionForm.value.workbench.trim()) {
    decisionNotice.value = { ok: false, message: '请填写凭单编号与交回工作台编号' }
    return
  }
  busy.value = 'decision'
  try {
    const result = await exchangeApi.returnDecision(decisionForm.value.voucher.trim(), {
      workbench_id: decisionForm.value.workbench.trim(),
      decision: decisionForm.value.decision,
      final_category: decisionForm.value.category.trim() || undefined,
      opinion: decisionForm.value.opinion.trim() || undefined,
      prediction_id: decisionForm.value.prediction.trim() || undefined,
      offline: true,
    })
    decisionResult.value = result
    decisionNotice.value = { ok: Boolean(result.ok), message: result.message || (result.ok ? '交回成功' : '交回被拒绝') }
    await loadAll()
    if (detail.value?.package_id) await openPackage(detail.value)
  } catch (error) {
    decisionNotice.value = { ok: false, message: error instanceof Error ? error.message : '决定交回失败' }
  } finally {
    busy.value = ''
  }
}

async function queryClaims() {
  try {
    const page = await exchangeApi.listClaims({
      workbench_id: claimQueryWorkbench.value.trim() || undefined,
    })
    claims.value = page.items
  } catch (error) {
    pageError.value = error instanceof Error ? error.message : '领取记录查询失败'
  }
}

onMounted(loadAll)
</script>

<style scoped>
.exchange-page .panel {
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 16px 18px;
  margin: 14px 0;
}
.panel-title {
  margin: 0 0 12px;
  font-size: 16px;
  color: #163e32;
}
.panel-head-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.ex-form {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  align-items: flex-end;
}
.ex-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: var(--muted);
  min-width: 180px;
}
.ex-field.grow { flex: 1 1 260px; }
.ex-field.grow-2 { flex: 1 1 320px; }
.ex-field input,
.ex-field select,
.ex-field textarea {
  font: inherit;
  border: 1px solid #9eafa4;
  border-radius: 6px;
  padding: 8px;
  background: #fff;
  color: #192e27;
}
.ex-field textarea { resize: vertical; }
.hint { font-size: 12px; color: var(--muted); margin: 8px 0 0; }
.notice {
  margin-top: 12px;
  padding: 10px 12px;
  border-radius: 8px;
  font-size: 13px;
  line-height: 1.6;
  white-space: pre-wrap;
}
.notice-empty { display: none; }
.notice-ok { background: #e9f5ec; border: 1px solid #b7dcbf; color: #1d6b35; }
.notice-error { background: #fdeceb; border: 1px solid #f3b8b2; color: #b42318; }
.badge {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 12px;
  white-space: nowrap;
  background: #eef2f0;
  color: #50665e;
}
.badge.ok { background: #e2f3e6; color: #1d6b35; }
.badge.bad { background: #fdeceb; color: #b42318; }
.badge.warn { background: #fdf3e0; color: #9a6700; }
.badge.muted { background: #eef2f0; color: #50665e; }
.mono { font-family: "IBM Plex Mono", ui-monospace, monospace; font-size: 12px; }
.small { font-size: 11px; }
.nowrap { white-space: nowrap; }
.wrap { min-width: 160px; }
.stat-value.ok { color: #1d6b35; }
.stat-value.bad { color: #b42318; }
.verify-banner {
  border-radius: 8px;
  padding: 10px 14px;
  font-size: 13px;
  margin-bottom: 14px;
  border: 1px solid;
}
.verify-banner.ok { background: #e9f5ec; border-color: #b7dcbf; color: #1d6b35; }
.verify-banner.bad { background: #fdeceb; border-color: #f3b8b2; color: #b42318; }
.detail-grid {
  display: grid;
  grid-template-columns: minmax(280px, 1fr) minmax(320px, 1.4fr);
  gap: 18px;
}
@media (max-width: 900px) { .detail-grid { grid-template-columns: 1fr; } }
.kv-block h4, .detail-panel h4 { margin: 14px 0 6px; font-size: 14px; color: #344e40; }
.kv { display: grid; grid-template-columns: 96px 1fr; gap: 6px 10px; margin: 0; font-size: 13px; }
.kv dt { color: var(--muted); }
.kv dd { margin: 0; word-break: break-all; }
.original-text {
  margin: 0;
  padding: 12px 14px;
  background: #f6f8f5;
  border-left: 4px solid #708c70;
  border-radius: 6px;
  font-size: 13px;
  line-height: 1.8;
  white-space: pre-wrap;
}
.explanation-text { font-size: 13px; line-height: 1.8; background: #fafbf8; padding: 10px 12px; border-radius: 6px; }
.tag-row { display: flex; flex-wrap: wrap; gap: 6px; margin: 6px 0; }
.tag { background: #e6ede7; color: #344e40; border-radius: 6px; padding: 2px 8px; font-size: 12px; }
.detail-actions { display: flex; flex-wrap: wrap; gap: 10px; margin: 14px 0; align-items: center; }
.upload-btn { position: relative; display: inline-flex; align-items: center; min-height: 40px; cursor: pointer; }
.upload-btn input[type="file"] { position: absolute; inset: 0; opacity: 0; cursor: pointer; }
.voucher-card {
  border: 1px dashed #708c70;
  border-radius: 8px;
  padding: 10px 14px;
  display: flex;
  flex-wrap: wrap;
  gap: 8px 18px;
  font-size: 13px;
  background: #fafbf8;
}
.voucher-card .label { color: var(--muted); }
.qualification-box, .conflict-box, .success-box {
  margin-top: 12px;
  border-radius: 8px;
  padding: 12px 14px;
  font-size: 13px;
}
.qualification-box { background: #f4f8f3; border: 1px solid #cdddc9; }
.conflict-box { background: #fdeceb; border: 1px solid #f3b8b2; }
.success-box { background: #e9f5ec; border: 1px solid #b7dcbf; color: #1d6b35; }
.pre-json {
  background: #1e293b;
  color: #e2e8f0;
  border-radius: 6px;
  padding: 10px 12px;
  font-size: 12px;
  overflow-x: auto;
  margin: 8px 0 0;
}
</style>
