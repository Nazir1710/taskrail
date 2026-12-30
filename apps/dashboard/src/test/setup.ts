/** What jsdom lacks, and a clean document for every test. */
import '@testing-library/jest-dom/vitest'
import { cleanup } from '@testing-library/react'
import { afterEach } from 'vitest'

// React Flow and Recharts measure their containers, which jsdom never lays out. These stand-ins
// follow the React Flow testing guide: every element has the size its style names.
class FakeResizeObserver implements ResizeObserver {
  constructor(private readonly callback: ResizeObserverCallback) {}
  observe(target: Element) {
    this.callback(
      [{ target, contentRect: target.getBoundingClientRect() } as ResizeObserverEntry],
      this,
    )
  }
  unobserve() {}
  disconnect() {}
}

class FakeDOMMatrix {
  m22: number
  constructor(transform?: string) {
    this.m22 = Number(transform?.match(/scale\(([\d.]+)\)/)?.[1] ?? 1)
  }
}

// Node 25 has a `localStorage` of its own that hides the one of jsdom and does not work.
const stored = new Map<string, string>()
const storage = {
  getItem: (key: string) => stored.get(key) ?? null,
  setItem: (key: string, value: string) => void stored.set(key, value),
  removeItem: (key: string) => void stored.delete(key),
  clear: () => stored.clear(),
}

// Not `vi.stubGlobal`: the tests undo their own stubs, and these must stay.
for (const [name, value] of Object.entries({
  ResizeObserver: FakeResizeObserver,
  DOMMatrixReadOnly: FakeDOMMatrix,
  localStorage: storage,
})) {
  Object.defineProperty(globalThis, name, { configurable: true, value })
}
Object.defineProperties(HTMLElement.prototype, {
  offsetHeight: {
    get(this: HTMLElement) {
      return parseFloat(this.style.height) || 1
    },
  },
  offsetWidth: {
    get(this: HTMLElement) {
      return parseFloat(this.style.width) || 1
    },
  },
})
Object.assign(SVGElement.prototype, { getBBox: () => ({ x: 0, y: 0, width: 0, height: 0 }) })

// As index.html has it.
document.documentElement.className = 'dark'

afterEach(() => {
  cleanup()
  localStorage.clear()
  document.documentElement.className = 'dark'
})
