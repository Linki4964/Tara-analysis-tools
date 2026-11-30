import type { DrawShape } from './shapes';

/** Copy visible board labels into a human-editable note. No model or inference. */
export function buildLocalItemDraft(name: string, shapes: DrawShape[]): string {
  const components = shapes.filter(s => ((s.kind === 'rect' && !s.dashed) || s.kind === 'circle') && s.text?.trim());
  const notes = shapes.filter(s => s.kind === 'text' && s.text?.trim());
  const lines = [
    `系统名称：${name || '系统架构图'}`,
    '来源：画板文字摘录（人工草稿，尚未进行 AI 解析或确认）。',
    '',
    '【画板中的组件名称】',
    ...components.map(s => `- ${s.text.trim()}`),
  ];
  if (notes.length) lines.push('', '【画板内其他文字标注（请人工核对归属）】', ...notes.map(s => `- ${s.text.trim()}`));
  const labels = shapes.filter(s => s.kind === 'arrow' && s.text?.trim());
  if (labels.length) lines.push('', '【画板已有的连线名称（仅文字摘录）】', ...labels.map(s => `- ${s.text.trim()}`));
  return lines.join('\n');
}
