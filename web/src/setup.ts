import { createContext } from 'react'

/** Opens the Settings page; null where it can't be opened (onboarding). App provides it. */
export const OpenSettings = createContext<(() => void) | null>(null)

// Why a control is switched off, shown next to it.
export const needsModel = (what: string) => `To use ${what}, add an Anthropic API key or set up a local model in Settings.`
export const needsKey = (what: string) => `To ${what}, add an Anthropic API key in Settings.`
