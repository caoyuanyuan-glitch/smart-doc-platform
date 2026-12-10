import { createRouter, createWebHistory } from 'vue-router'
import { SHOW_COMPETITOR_MODULE } from '@/constants/features'

const Login = () => import('@/views/Login.vue')
const Home = () => import('@/views/Home.vue')
const Review = () => import('@/views/Review.vue')
const ReviewDashboard = () => import('@/views/ReviewDashboard.vue')
const FalsePositiveMemory = () => import('@/views/FalsePositiveMemory.vue')
const Polish = () => import('@/views/Polish.vue')
const PolishLab = () => import('@/views/PolishLab.vue')
const PolishStats = () => import('@/views/PolishStats.vue')
const PolishTextSessions = () => import('@/views/PolishTextSessions.vue')
const PolishDocumentSessions = () => import('@/views/PolishDocumentSessions.vue')
const PolishHistory = () => import('@/views/PolishHistory.vue')
const QA = () => import('@/views/QA.vue')
const QAManual = () => import('@/views/QADoc.vue')
const QADashboard = () => import('@/views/QADashboard.vue')
const QAHistory = () => import('@/views/QAHistory.vue')
const Generate = () => import('@/views/Generate.vue')
const DocGenerator = () => import('@/views/DocGenerator.vue')
const Compare = () => import('@/views/Compare.vue')
const CompareParams = () => import('@/views/CompareParams.vue')
const Competitor = () => import('@/views/Competitor.vue')
const CompetitorCompare = () => import('@/views/CompetitorCompare.vue')
const Convert = () => import('@/views/Convert.vue')
const Terms = () => import('@/views/Terms.vue')
const Users = () => import('@/views/Users.vue')
const Translate = () => import('@/views/Translate.vue')
const TranslateDoc = () => import('@/views/TranslateDoc.vue')
const TranslateHistory = () => import('@/views/TranslateHistory.vue')
const TranslatePreview = () => import('@/views/TranslatePreview.vue')
const TranslateStats = () => import('@/views/TranslateStats.vue')
const Knowledge = () => import('@/views/Knowledge.vue')
const KnowledgeUsage = () => import('@/views/KnowledgeUsage.vue')
const PolishPreview = () => import('@/views/PolishPreview.vue')
const RulesManage = () => import('@/views/RulesManage.vue')
const SpellCheck = () => import('@/views/SpellCheck.vue')
const SpellCheckHistory = () => import('@/views/SpellCheckHistory.vue')
const WhiteList = () => import('@/views/WhiteList.vue')
const Feedback = () => import('@/views/Feedback.vue')

const routes = [
  {
    path: '/login',
    name: 'Login',
    component: Login,
    meta: { public: true }
  },
  {
    path: '/',
    name: 'Home',
    component: Home
  },
  {
    path: '/review/dashboard',
    name: 'ReviewDashboard',
    component: ReviewDashboard
  },
  {
    path: '/review',
    name: 'Review',
    component: Review
  },
  {
    path: '/review/tasks',
    name: 'ReviewTasks',
    component: Review
  },
  {
    path: '/review/rules',
    name: 'ReviewRules',
    component: Review,
    meta: { adminOnly: true }
  },
  {
    path: '/review/false-positive-memory',
    name: 'FalsePositiveMemory',
    component: FalsePositiveMemory,
    meta: { adminOnly: true }
  },
  {
    path: '/review/basis',
    redirect: '/review'
  },
  {
    path: '/review/spell-check',
    name: 'SpellCheck',
    component: SpellCheck
  },
  {
    path: '/review/spell-check/history',
    name: 'SpellCheckHistory',
    component: SpellCheckHistory
  },
  {
    path: '/review/spell-check/whitelist',
    name: 'WhiteList',
    component: WhiteList
  },
  {
    path: '/polish/stats',
    name: 'PolishStats',
    component: PolishStats
  },
  {
    path: '/polish/stats/text-sessions',
    name: 'PolishTextSessions',
    component: PolishTextSessions,
    meta: { adminOnly: true }
  },
  {
    path: '/polish/stats/document-sessions',
    name: 'PolishDocumentSessions',
    component: PolishDocumentSessions,
    meta: { adminOnly: true }
  },
  {
    path: '/polish',
    name: 'Polish',
    component: PolishLab
  },
  {
    path: '/polish/document',
    name: 'PolishDocument',
    component: PolishLab
  },
  {
    path: '/polish/candidates',
    name: 'PolishCandidates',
    component: PolishLab,
    meta: { adminOnly: true }
  },
  {
    path: '/polish-lab',
    redirect: '/polish'
  },
  {
    path: '/polish-lab/document',
    redirect: '/polish/document'
  },
  {
    path: '/polish-lab/candidates',
    redirect: '/polish/candidates'
  },
  {
    path: '/polish/history',
    name: 'PolishHistory',
    component: PolishHistory
  },
  {
    path: '/polish/preview/:id',
    name: 'PolishPreview',
    component: PolishPreview
  },
  {
    path: '/tools/doc-polish',
    redirect: '/polish/document'
  },
  {
    path: '/tools/doc-generator',
    name: 'DocGenerator',
    component: DocGenerator
  },
  {
    path: '/tools/polish-rules',
    name: 'RulesManage',
    component: RulesManage,
    meta: { adminOnly: true }
  },
  {
    path: '/qa',
    name: 'QA',
    component: QA
  },
  {
    path: '/qa/manual',
    name: 'QAManual',
    component: QAManual
  },
  {
    path: '/qa/docs',
    redirect: '/qa/manual'
  },
  {
    path: '/qa/dashboard',
    name: 'QADashboard',
    component: QADashboard,
    meta: { adminOnly: true }
  },
  {
    path: '/qa/history',
    redirect: '/qa/history/general'
  },
  {
    path: '/qa/history/general',
    name: 'QAHistoryGeneral',
    component: QAHistory,
    meta: { adminOnly: true }
  },
  {
    path: '/qa/history/doc',
    name: 'QAHistoryDoc',
    component: QAHistory,
    meta: { adminOnly: true }
  },
  {
    path: '/qa/feedback',
    name: 'Feedback',
    component: Feedback,
    meta: { adminOnly: true }
  },
  {
    path: '/generate',
    name: 'Generate',
    redirect: '/generate/image-descriptions'
  },
  {
    path: '/generate/image-descriptions',
    name: 'GenerateImageDescriptions',
    component: Generate
  },
  {
    path: '/generate/manual-draft',
    name: 'GenerateManualDraft',
    component: Generate
  },
  {
    path: '/generate/paragraph',
    name: 'GenerateParagraph',
    component: Generate
  },
  {
    path: '/generate/templates',
    name: 'GenerateTemplates',
    component: Generate
  },
  {
    path: '/compare',
    name: 'Compare',
    component: Compare
  },
  {
    path: '/compare/tasks',
    name: 'CompareTasks',
    component: Compare
  },
  {
    path: '/compare/params',
    name: 'CompareParams',
    component: CompareParams
  },
  {
    path: '/competitor',
    name: 'Competitor',
    component: Competitor,
    meta: { hiddenModule: 'competitor' }
  },
  {
    path: '/competitor/compare',
    name: 'CompetitorCompare',
    component: CompetitorCompare,
    meta: { hiddenModule: 'competitor' }
  },
  {
    path: '/competitor/tasks',
    name: 'CompetitorTasks',
    component: Competitor,
    meta: { hiddenModule: 'competitor' }
  },
  {
    path: '/convert',
    name: 'Convert',
    component: Convert
  },
  {
    path: '/convert/history',
    name: 'ConvertHistory',
    component: Convert
  },
  {
    path: '/terms',
    name: 'Terms',
    component: Terms
  },
  {
    path: '/users',
    name: 'Users',
    component: Users,
    meta: { adminOnly: true }
  },
  {
    path: '/translate',
    name: 'Translate',
    component: Translate
  },
  {
    path: '/translate/docs',
    name: 'TranslateDocs',
    component: TranslateDoc
  },
  {
    path: '/translate/history',
    name: 'TranslateHistory',
    component: TranslateHistory
  },
  {
    path: '/translate/preview/:id',
    name: 'TranslatePreview',
    component: TranslatePreview
  },
  {
    path: '/translate/stats',
    name: 'TranslateStats',
    component: TranslateStats
  },
  {
    path: '/knowledge',
    name: 'Knowledge',
    component: Knowledge
  },
  {
    path: '/knowledge/stats',
    name: 'KnowledgeUsage',
    component: KnowledgeUsage,
    meta: { adminOnly: true }
  },
  {
    path: '/knowledge/:id',
    name: 'KnowledgeFolder',
    component: Knowledge
  },
  {
    path: '/feedback',
    redirect: '/qa/feedback'
  }
]

const router = createRouter({
  history: createWebHistory(),
  routes
})

router.beforeEach((to, from, next) => {
  const token = localStorage.getItem('token')
  if (to.meta.public) {
    next()
    return
  }
  if (!token) {
    next('/login')
    return
  }
  if (to.meta.hiddenModule === 'competitor' && !SHOW_COMPETITOR_MODULE) {
    next('/')
    return
  }
  if (to.meta.adminOnly) {
    let role = ''
    try {
      role = JSON.parse(localStorage.getItem('user') || 'null')?.role || ''
    } catch {
      role = ''
    }
    if (role !== 'admin') {
      next('/')
      return
    }
  }
  next()
})

export default router
