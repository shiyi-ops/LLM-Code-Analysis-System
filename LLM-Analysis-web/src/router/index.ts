import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router'

const routes: RouteRecordRaw[] = [
  {
    path: '/',
    component: () => import('@/layouts/AppLayout.vue'),
    children: [
      {
        path: '',
        name: 'home',
        component: () => import('@/views/HomeView.vue'),
        meta: { title: '提交审查' },
      },
      {
        path: 'reviews',
        name: 'history',
        component: () => import('@/views/HistoryView.vue'),
        meta: { title: '审查历史' },
      },
      {
        path: 'reviews/:id',
        name: 'review-detail',
        component: () => import('@/views/ReviewDetailView.vue'),
        meta: { title: '审查详情' },
      },
      {
        path: 'eval',
        name: 'eval',
        component: () => import('@/views/EvalView.vue'),
        meta: { title: '批量评测' },
      },
    ],
  },
  { path: '/:pathMatch(.*)*', redirect: '/' },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
  scrollBehavior: () => ({ top: 0 }),
})

router.afterEach((to) => {
  const title = typeof to.meta.title === 'string' ? to.meta.title : ''
  document.title = title ? `${title} · LLM 分析系统` : 'LLM 分析系统'
})

export default router
