import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App'
import { ThemeProvider } from '@/components/theme-provider'
import { DirectionProvider } from '@/components/ui/direction'
import { TooltipProvider } from '@/components/ui/tooltip'
// Roboto, bundled: NeginDS sets Latin and digits in it (see index.css).
import '@fontsource-variable/roboto'
import './index.css'

// DirectionProvider is what makes Radix flip: without it, menus, selects and
// popovers keep their left-to-right keyboard and placement logic even though
// <html dir="rtl"> makes the layout look correct.
ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <ThemeProvider defaultTheme="light">
      <DirectionProvider dir="rtl">
        <TooltipProvider delayDuration={200}>
          <App/>
        </TooltipProvider>
      </DirectionProvider>
    </ThemeProvider>
  </React.StrictMode>
)
