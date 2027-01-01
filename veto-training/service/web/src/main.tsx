import { createApp, h } from 'vue';
import { ConfigProvider } from 'reka-ui';
import '@focess/ui/style.css';
import './trainer.css';
import App from './App';

const nonce = document.querySelector<HTMLMetaElement>('meta[name="csp-nonce"]')?.content;
// A stable gutter already reserves the scrollbar width when a popup locks scrolling.
const scrollBody = !CSS.supports('scrollbar-gutter', 'stable both-edges');
createApp({
  render: () => h(ConfigProvider, { nonce, scrollBody }, { default: () => h(App) }),
}).mount('#root');
