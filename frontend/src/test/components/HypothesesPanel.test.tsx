import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'

import type { PotentialBug } from '../../api/types'
import { HypothesesPanel } from '../../components/HypothesesPanel'

const BUG: PotentialBug = {
  description: 'Off-by-one in add',
  source_file: 'calc.py',
  line_span: [1, 5],
  confidence: 0.8,
  rationale: 'Failing asserts cluster on add.',
  model: 'qwen2.5-coder:7b',
}

describe('HypothesesPanel', () => {
  it('renders nothing without hypotheses', () => {
    const { container } = render(<HypothesesPanel bugs={[]} />)
    expect(container.firstChild).toBeNull()
  })

  it('marks model output as unverified hypothesis', () => {
    render(<HypothesesPanel bugs={[BUG]} />)
    expect(screen.getByText('AI hypotheses')).toBeDefined()
    expect(
      screen.getByText('Model suggestions — unverified. They may be wrong.'),
    ).toBeDefined()
    expect(screen.getByText('Off-by-one in add')).toBeDefined()
    expect(screen.getByText('calc.py')).toBeDefined()
    expect(screen.getByText('confidence 0.80')).toBeDefined()
    expect(screen.getByText('model qwen2.5-coder:7b')).toBeDefined()
  })
})
