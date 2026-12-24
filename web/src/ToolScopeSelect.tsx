import { ChevronDown } from 'lucide-react'
import { toolScopes } from './api'
import type { ToolScope } from './types'

export function ToolScopeSelect({
  value,
  onChange,
  compact = false,
  requireFile = false,
}: {
  value: ToolScope
  onChange: (value: ToolScope) => void
  compact?: boolean
  requireFile?: boolean
}) {
  const hint = toolScopes[value].description
  const options = (
    <select
      aria-label={compact ? '消息工具范围' : '任务工具范围'}
      title={hint}
      value={value}
      onChange={(e) => onChange(e.target.value as ToolScope)}
    >
      {Object.entries(toolScopes).map(([k, v]) => (
        <option key={k} value={k} disabled={requireFile && (k === 'answer' || k === 'read')}>
          {v.name}
        </option>
      ))}
    </select>
  )
  if (compact)
    return (
      <span className={'scope-choice' + (value !== 'all' ? ' limited' : '')}>
        {options}
        <ChevronDown aria-hidden size={13} />
      </span>
    )
  return (
    <label>
      任务工具范围{options}
      <small>
        {hint}
        {requireFile ? ' 指定交付文件时需要允许文件修改。' : ''}
      </small>
    </label>
  )
}
