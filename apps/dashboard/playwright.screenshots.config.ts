import { defineConfig } from '@playwright/test'

import base from './playwright.config'

// Screenshots of a stack filled by deploy/dashboard_demo.py, written to screenshots/ or to
// SCREENSHOT_DIR. The pages show live data, so this is not part of the tests.
export default defineConfig({ ...base, testMatch: 'screenshots.ts' })
