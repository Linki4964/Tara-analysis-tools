import { useState } from 'react';
import { taraApi } from '../api/taraApi';
import type { Asset, SecurityProperties } from '../types/tara';

const evidenceChecks: { property: keyof SecurityProperties; label: string; question: string }[] = [
  { property: 'confidentiality', label: '保密性', question: '是否具备访问控制和数据保护措施的评审证据？' },
  { property: 'integrity', label: '完整性', question: '是否具备数据完整性校验及变更管理的评审证据？' },
  { property: 'availability', label: '可用性', question: '是否具备故障处理及恢复机制的评审证据？' },
  { property: 'authenticity', label: '真实性', question: '是否具备身份验证及授权管理的评审证据？' },
];

type Probe = { kind: 'idle' | 'loading' } | { kind: 'ok' | 'error'; detail: string };

/** Read-only defensive review. It never writes formal analysis results. */
export default function DefensiveReviewPanel({ assets, busy }: { assets: Asset[]; busy: boolean }) {
  const [probe, setProbe] = useState<Probe>({ kind: 'idle' });

  async function checkConnection() {
    setProbe({ kind: 'loading' });
    try {
      // Probe the active configuration with a harmless short request. Do not
      // transmit project data, retry the analysis, or change the configuration.
      const result = await taraApi.testConfig({ provider: 'auto', api_key: '' });
      setProbe({ kind: 'ok', detail: `${result.provider} / ${result.model} · ${result.latencyMs} ms。短请求可用，但不能据此确认长任务不会触发网关超时。` });
    } catch (error) {
      setProbe({ kind: 'error', detail: error instanceof Error ? error.message : 'API 连通性测试失败。' });
    }
  }

  return (
    <section className="inventory-preview-panel" aria-label="网关诊断及离线防护核查">
      <div className="inventory-preview-heading">网关诊断 · 离线防护核查</div>
      <p className="inventory-preview-note">HTTP 524 由上游网关返回；延长本地等待时间无法消除网关的独立时限。已识别的资产不受影响。</p>
      <button className="btn-generate btn-generate--secondary" type="button" onClick={() => void checkConnection()} disabled={busy || probe.kind === 'loading'}>
        {probe.kind === 'loading' ? '正在测试 API…' : '测试当前 API 连通性'}
      </button>
      {(probe.kind === 'ok' || probe.kind === 'error') && (
        <p className="inventory-preview-note" role="status">{probe.kind === 'ok' ? '连接测试成功：' : '连接测试失败：'}{probe.detail}</p>
      )}
      <details>
        <summary className="inventory-preview-heading" style={{ cursor: 'pointer', marginTop: 12 }}>查看 {assets.length} 个资产的本地防护核查清单</summary>
        <p className="inventory-preview-note">按已记录的安全属性列出人工核查问题，无需调用模型。未核实项不代表发现了漏洞；此清单不写入正式分析结果。</p>
        <div className="inventory-preview-results">
          {assets.map((asset, index) => {
            const applicable = evidenceChecks.filter(check => asset.securityProperties?.[check.property] === true);
            return (
              <div className="inventory-preview-item" key={`${asset.assetId}-${index}`}>
                <strong>{asset.assetName}</strong><span>{asset.assetType}</span>
                {applicable.length === 0 && <p>未标记适用的安全属性，请人工确认。</p>}
                {applicable.map(check => <p key={check.property}>{check.label}：{check.question}</p>)}
                <p>通用：是否具备权限审计、日志留存与责任追溯记录？</p>
              </div>
            );
          })}
        </div>
      </details>
    </section>
  );
}
