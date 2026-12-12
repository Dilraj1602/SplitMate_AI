import { useEffect, useState } from 'react'
import { Moon, Sun } from 'lucide-react'

type Theme = 'light' | 'dark'

function initialTheme(): Theme {
  if (document.documentElement.dataset.theme === 'dark') return 'dark'
  try { return window.localStorage.getItem('splitmate-theme') === 'dark' ? 'dark' : 'light' }
  catch { return 'light' }
}

export function ThemeToggle() {
  const [theme, setTheme] = useState<Theme>(initialTheme)

  useEffect(() => {
    document.documentElement.dataset.theme = theme
    document.querySelector('meta[name="theme-color"]')?.setAttribute('content', theme === 'dark' ? '#0d1117' : '#f7f6f2')
    try { window.localStorage.setItem('splitmate-theme', theme) }
    catch { /* Theme stays active for this page if storage is unavailable. */ }
  }, [theme])

  const nextTheme = theme === 'dark' ? 'light' : 'dark'
  return <button type="button" className="icon-button theme-toggle" aria-label={`Switch to ${nextTheme} theme`} title={`Switch to ${nextTheme} theme`} onClick={() => setTheme(nextTheme)}>{theme === 'dark' ? <Sun size={18}/> : <Moon size={18}/>}</button>
}
