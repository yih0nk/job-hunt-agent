import { useCallback, useEffect, useRef, useState } from 'react'

/** Fetch on mount: ends in data or an error message, never a stuck spinner; retry() runs it again. */
export function useLoad<T>(fetcher: () => Promise<T>) {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [attempt, setAttempt] = useState(0)
  const fn = useRef(fetcher)
  useEffect(() => { fn.current = fetcher })
  useEffect(() => {
    let live = true
    fn.current().then(d => { if (live) setData(d) }, e => { if (live) setError((e as Error).message) })
    return () => { live = false }
  }, [attempt])
  const retry = useCallback(() => { setError(null); setAttempt(a => a + 1) }, [])
  return { data, setData, error, retry }
}
