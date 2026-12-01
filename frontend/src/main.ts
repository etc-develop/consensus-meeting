import { createApp } from 'vue';
import 'katex/dist/katex.min.css';
import './style.css';
import App from './App.vue';
import AdminReviewPage from './components/AdminReviewPage.vue';

const isAdminRoute =
	window.location.pathname === '/admin' ||
	window.location.hash.startsWith('#/admin');

createApp(isAdminRoute ? AdminReviewPage : App).mount('#app');
