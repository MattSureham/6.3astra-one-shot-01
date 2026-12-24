import { Component, type ReactNode } from 'react'
import { createRoot } from 'react-dom/client'
import App from './App'
import './style.css'
import './workspace.css'
import './views.css'

class Boundary extends Component<{ children: ReactNode }, { problem: string }> {
  state = { problem: '' }
  static getDerivedStateFromError(error: Error) {
    return { problem: error.message }
  }
  render() {
    return this.state.problem ? (
      <main className="fatal">
        <img src="/astra.svg" width="40" alt="Astra" />
        <h2>工作台未能显示此视图</h2>
        <p>{this.state.problem}</p>
        <button className="btn" onClick={() => location.reload()}>
          重新载入
        </button>
      </main>
    ) : (
      this.props.children
    )
  }
}
createRoot(document.getElementById('root')!).render(
  <Boundary>
    <App />
  </Boundary>,
)
