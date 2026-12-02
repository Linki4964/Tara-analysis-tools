import type { Asset, CiaProperty } from '../types/tara';

export const ciaProperties = [
  ['confidentiality', '保密性', 'C'],
  ['integrity', '完整性', 'I'],
  ['availability', '可用性', 'A'],
] as const;

export default function AssetCiaProperties({ asset, compact = false, disabled, onToggle }: {
  asset: Asset;
  compact?: boolean;
  disabled?: boolean;
  onToggle?: (property: CiaProperty, enabled: boolean) => void;
}) {
  return <span className={compact ? 'asset-review-cia' : 'security-props'} aria-label="CIA 属性">
    {ciaProperties.map(([key, label, initial]) => {
      const enabled = asset.securityProperties?.[key] === true;
      const className = `security-prop security-prop--${enabled}`;
      const text = compact ? initial : label;
      return onToggle ? (
        <button key={key} type="button" className={`${className} security-prop-toggle`} aria-pressed={enabled}
          disabled={disabled} onClick={() => onToggle(key, !enabled)}>{text}</button>
      ) : (
        <span key={key} className={className} title={`${label}：${enabled ? '是' : '否'}`}>{text}</span>
      );
    })}
  </span>;
}
