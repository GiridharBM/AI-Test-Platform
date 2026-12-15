import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'

import { DiffView } from '../../components/DiffView'

describe('DiffView', () => {
  it('shows file, location, and both sides with line numbers', () => {
    render(
      <DiffView
        filePath="calc.py"
        sourceLocation="L12"
        before="return a - b"
        after="return a + b"
      />,
    )
    expect(screen.getByText('calc.py')).toBeDefined()
    expect(screen.getByText('L12')).toBeDefined()
    expect(screen.getByText('Before — current source')).toBeDefined()
    expect(screen.getByText('After — proposed change')).toBeDefined()
    expect(screen.getByText('return a - b')).toBeDefined()
    expect(screen.getByText('return a + b')).toBeDefined()
    expect(screen.getAllByText('12')).toHaveLength(2)
  })

  it('renders without a location', () => {
    render(<DiffView filePath="calc.py" before="a" after="b" />)
    expect(screen.getByText('calc.py')).toBeDefined()
    expect(screen.getByText('a')).toBeDefined()
    expect(screen.getByText('b')).toBeDefined()
  })
})
