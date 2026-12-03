/** 复核交换材料包专用接口封装：材料包、凭单、领取资格、离线决定。 */
import { request } from './client'

export type ExchangeEnvelope = Record<string, any>

export type ExchangeActionResult = {
  ok: boolean
  message?: string
  code?: string
  [key: string]: any
}

async function readJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await request(path, init)
  const text = await response.text()
  let data: any = null
  try {
    data = text ? JSON.parse(text) : null
  } catch {
    throw new Error(`接口返回无法解析（HTTP ${response.status}）`)
  }
  if (!response.ok && data && typeof data === 'object' && 'message' in data) {
    throw new Error(String(data.message))
  }
  return data as T
}

function query(params: Record<string, string | number | undefined>): string {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== '') search.set(key, String(value))
  }
  const text = search.toString()
  return text ? `?${text}` : ''
}

export const exchangeApi = {
  overview(): Promise<Record<string, any>> {
    return readJson('/api/exchange/overview')
  },

  listPackages(params: Record<string, string | number | undefined> = {}): Promise<{
    items: Record<string, any>[]
    total: number
    page: number
    size: number
  }> {
    return readJson(`/api/exchange/packages${query(params)}`)
  },

  createPackage(body: {
    prediction_id?: number | string
    idempotency_key?: string
    operator?: string
    note?: string
  }): Promise<ExchangeActionResult> {
    return readJson('/api/exchange/packages', {
      method: 'POST',
      body: JSON.stringify(body),
    })
  },

  getPackage(packageId: string): Promise<{ ok: boolean; package: Record<string, any> }> {
    return readJson(`/api/exchange/packages/${encodeURIComponent(packageId)}`)
  },

  openPackage(packageId: string): Promise<Record<string, any>> {
    return readJson(`/api/exchange/packages/${encodeURIComponent(packageId)}/open`)
  },

  verifyMaterial(material: ExchangeEnvelope): Promise<Record<string, any>> {
    return readJson('/api/exchange/material/verify', {
      method: 'POST',
      body: JSON.stringify({ material }),
    })
  },

  async downloadMaterial(packageId: string, materialName?: string): Promise<void> {
    const response = await request(
      `/api/exchange/packages/${encodeURIComponent(packageId)}/material`,
    )
    if (!response.ok) throw new Error('原始材料文件下载失败')
    const blob = await response.blob()
    const url = URL.createObjectURL(blob)
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = materialName || `复核交换材料包-${packageId}.json`
    document.body.appendChild(anchor)
    anchor.click()
    document.body.removeChild(anchor)
    URL.revokeObjectURL(url)
  },

  claimVoucher(
    voucherCode: string,
    body: { workbench_id: string; workbench_name?: string; prediction_id?: number | string },
  ): Promise<ExchangeActionResult> {
    return readJson(`/api/exchange/vouchers/${encodeURIComponent(voucherCode)}/claim`, {
      method: 'POST',
      body: JSON.stringify(body),
    })
  },

  returnDecision(
    voucherCode: string,
    body: {
      workbench_id: string
      decision?: string
      final_category?: string
      opinion?: string
      prediction_id?: number | string
      offline?: boolean
    },
  ): Promise<ExchangeActionResult> {
    return readJson(`/api/exchange/vouchers/${encodeURIComponent(voucherCode)}/decisions`, {
      method: 'POST',
      body: JSON.stringify(body),
    })
  },

  identityCheck(
    voucherCode: string,
    body: { workbench_id: string; prediction_id?: number | string },
  ): Promise<ExchangeActionResult> {
    return readJson(`/api/exchange/vouchers/${encodeURIComponent(voucherCode)}/identity-check`, {
      method: 'POST',
      body: JSON.stringify(body),
    })
  },

  listClaims(params: Record<string, string | undefined> = {}): Promise<{
    items: Record<string, any>[]
    total: number
  }> {
    return readJson(`/api/exchange/claims${query(params)}`)
  },

  listDecisions(params: Record<string, string | undefined> = {}): Promise<{
    items: Record<string, any>[]
    total: number
  }> {
    return readJson(`/api/exchange/decisions${query(params)}`)
  },
}
