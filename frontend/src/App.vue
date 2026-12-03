<template>
  <div class="app-shell">
    <aside class="app-side">
      <h1 class="app-title">案例归因台</h1>
      <nav class="nav-list">
        <RouterLink
          v-for="item in navItems"
          :key="item.path"
          :to="item.path"
          class="nav-item"
          :data-testid="item.testid ?? `nav-${item.key}`"
        >
          {{ item.label }}
        </RouterLink>
      </nav>
    </aside>
    <main class="app-main">
      <header class="app-head">
        <span class="head-desc">本地文本分类模型根据标注案例判断问题归属类别，展示判断依据，并将低置信度预测交给人工复核。</span>
      </header>
      <RouterView :key="$route.path" />
    </main>
  </div>
</template>

<script setup lang="ts">
const navItems = [
  { key: "overview", label: "运营概览", path: "/" },
  { key: "case", label: "案例登记", path: "/case" },
  { key: "category", label: "分类树", path: "/category" },
  { key: "annotation", label: "标注样本", path: "/annotation" },
  { key: "model", label: "模型版本", path: "/model" },
  { key: "prediction", label: "预测结果", path: "/prediction" },
  { key: "confidence", label: "置信度规则", path: "/confidence" },
  { key: "review", label: "人工复核", path: "/review" },
  { key: "exchange", label: "复核交换台", path: "/exchange", testid: "nav-exchange" },
  { key: "feedback", label: "纠错反馈", path: "/feedback" },
  { key: "metric", label: "性能指标", path: "/metric" },
  { key: "entity", label: "实体提取", path: "/entity" },
  { key: "keyword", label: "关键词映射", path: "/keyword" },
  { key: "batch", label: "批量处理", path: "/batch" },
  { key: "source", label: "数据来源", path: "/source" },
  { key: "export", label: "导出报告", path: "/export" },
  { key: "audit", label: "审计追踪", path: "/audit" },
  { key: "threshold", label: "阈值配置", path: "/threshold" },
  { key: "retrain", label: "重训触发", path: "/retrain" },
  { key: "comparison", label: "对比视图", path: "/comparison" },
  { key: "tag", label: "标签建议", path: "/tag" },
  { key: "overdue", label: "超时提醒", path: "/overdue" },
]
</script>
