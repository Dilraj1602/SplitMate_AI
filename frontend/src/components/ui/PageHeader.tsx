import type { ReactNode } from 'react'
import { ArrowLeft } from 'lucide-react'
import { useLocation, useNavigate } from 'react-router-dom'

export function PageHeader({ title, description, eyebrow, action, backTo }: {
  title: string
  description?: string
  eyebrow?: string
  action?: ReactNode
  backTo?: string
}) {
  const navigate = useNavigate()
  const location = useLocation()
  const canGoBack = window.history.state?.idx > 0
  const parentPath = location.pathname.slice(0, location.pathname.lastIndexOf('/')) || '/app'
  const showBack = location.pathname !== '/app' && location.pathname !== '/'
  function goBack() {
    if (canGoBack) navigate(-1)
    else navigate(backTo || parentPath)
  }

  return <header className="page-header">
    <div className="page-header-copy">{showBack && <button className="page-back-button" type="button" onClick={goBack}><ArrowLeft size={16}/>Back</button>}{eyebrow && <p className="eyebrow">{eyebrow}</p>}<h1>{title}</h1>{description && <p className="page-description">{description}</p>}</div>
    {action && <div className="page-actions">{action}</div>}
  </header>
}
