import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App.tsx'
import { setupTransport } from './api/setup'
import { FeedbackProvider } from './components/feedback'
import { AppProvider } from './lib/app'
import { RouterProvider } from './lib/router'

void setupTransport().then(() =>
  createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <RouterProvider>
      <FeedbackProvider>
        <AppProvider>
          <App />
        </AppProvider>
      </FeedbackProvider>
    </RouterProvider>
  </StrictMode>,
  ),
)
