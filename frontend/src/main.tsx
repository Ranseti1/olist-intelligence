import ReactDOM from 'react-dom/client'
import App from './App'
import './styles.css'

// 生产构建与开发调试均保持单次挂载，避免 StrictMode 双发导致后端并发查询翻倍
ReactDOM.createRoot(document.getElementById('root')!).render(<App />)

