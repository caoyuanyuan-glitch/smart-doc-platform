import axios from 'axios'

const instance = axios.create({
  baseURL: '/api',
  timeout: 600000
})

instance.interceptors.request.use(
  (config) => {
    const token = localStorage.getItem('token')
    if (token) {
      config.headers.Authorization = `Bearer ${token}`
    }
    return config
  },
  (error) => {
    return Promise.reject(error)
  }
)

instance.interceptors.response.use(
  (response) => response,
  (error) => {
    if (error.response && error.response.status === 401) {
      localStorage.removeItem('token')
      localStorage.removeItem('user')
      window.location.href = '/login'
    }
    console.error('API Error:', error.response?.status, error.response?.data || error.message)
    return Promise.reject(error)
  }
)

export { instance }

export function getAPIErrorMessage(error, fallback = '请求失败') {
  const detail = error?.response?.data?.detail
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) return detail.map(item => item.msg || JSON.stringify(item)).join('; ')
  if (detail) return JSON.stringify(detail)
  if (error?.response?.status) return `${fallback} (HTTP ${error.response.status})`
  if (error?.code === 'ECONNABORTED') return '请求超时，请稍后重试'
  if (!error?.response && (error?.message === 'Network Error' || error?.code === 'ERR_NETWORK')) {
    return '网络中断，文件未送达服务器。请刷新页面确认已登录后重试'
  }
  return error?.message || fallback
}

export function getKnowledgeLoadErrorMessage(error, fallback = '加载知识库失败') {
  if (error?.code === 'ECONNABORTED') {
    return '加载知识库超时，请稍后重试'
  }
  if (!error?.response) {
    return '知识库服务不可用，请确认后端服务已启动'
  }
  return getAPIErrorMessage(error, fallback)
}

function triggerBlobDownload(data, filename, mimeType = 'application/octet-stream') {
  const url = window.URL.createObjectURL(new Blob([data], { type: mimeType }))
  const link = document.createElement('a')
  link.href = url
  link.setAttribute('download', filename)
  document.body.appendChild(link)
  link.click()
  link.remove()
  window.URL.revokeObjectURL(url)
}

function downloadBlob(url, filename, options = {}) {
  return instance.get(url, {
    responseType: 'blob',
    transformResponse: [(data) => data],
    ...options
  }).then((response) => {
    triggerBlobDownload(response.data, filename)
    return response
  })
}

export async function getBlobErrorMessage(error, fallback = '下载失败') {
  const detail = error?.response?.data
  if (detail instanceof Blob) {
    try {
      const text = await detail.text()
      const parsed = JSON.parse(text)
      if (typeof parsed?.detail === 'string' && parsed.detail.trim()) {
        return parsed.detail
      }
    } catch {
      return error?.message || fallback
    }
  }
  return getAPIErrorMessage(error, fallback)
}

export const authAPI = {
  login: (username, password) => {
    const formData = new FormData()
    formData.append('username', username)
    formData.append('password', password)
    return instance.post('/auth/login', formData)
  },
  register: (username, password) => instance.post('/auth/register', { username, password }),
  getMe: () => instance.get('/auth/users/me'),
}

export const systemAPI = {
  getAIStatus: () => instance.get('/system/ai-status', { timeout: 70000 }),
  warmupAI: () => instance.post('/system/ai-warmup', {}, { timeout: 70000 }),
  getAIUsage: (limit = 50) => instance.get('/system/ai-usage', {
    params: { limit },
    timeout: 15000
  })
}

export const userAPI = {
  list: (params = {}) => instance.get('/auth/users', { params }),
  create: (data) => instance.post('/auth/users', data),
  get: (id) => instance.get(`/auth/users/${id}`),
  update: (id, data) => instance.put(`/auth/users/${id}`, data),
  updateStatus: (id, status) => instance.put(`/auth/users/${id}/status`, null, { params: { status } }),
  resetPassword: (id, newPassword) => instance.post(`/auth/users/${id}/reset-password`, { new_password: newPassword }),
}

export const documentAPI = {
  upload: (file, config = {}) => {
    const formData = new FormData()
    formData.append('file', file)
    return instance.post('/documents/upload/', formData, {
      ...config,
      headers: { ...config.headers, 'Content-Type': 'multipart/form-data' }
    })
  },
  list: () => instance.get('/documents/'),
  get: (id) => instance.get(`/documents/${id}`),
  delete: (id) => instance.delete(`/documents/${id}`)
}

export const reviewAPI = {
  create: (documentId, mode, provider, options = {}) => {
    const params = { mode, timeout: 300000 }
    if (provider) params.provider = provider
    if (options.force) params.force = true
    if (options.visual_document_id) params.visual_document_id = options.visual_document_id
    if (options.pairing_confirmed) params.pairing_confirmed = true
    return instance.post(`/review/${documentId}`, {}, { params })
  },
  createSnippet: (payload) => instance.post('/review/snippet', payload, { timeout: 300000 }),
  compareAudit: (mainFile, referenceFiles = [], mode = 'both') => {
    const formData = new FormData()
    const appendFile = (field, file) => {
      const raw = file?.raw || file
      const filename = raw?.name || file?.name || 'upload.bin'
      formData.append(field, raw, filename)
    }
    appendFile('main_file', mainFile)
    formData.append('mode', mode)
    referenceFiles.forEach((file) => appendFile('reference_files', file))
    return instance.post('/review/compare-audit/run', formData, {
      timeout: 300000
    })
  },
  get: (id) => instance.get(`/review/${id}`),
  getIssues: (id, params = {}) => instance.get(`/review/${id}/issues`, { params }),
  createManualIssue: (id, data) => instance.post(`/review/${id}/issues/manual`, data),
  getParsedText: (id) => instance.get(`/review/${id}/parsed-text`),
  getSourcePdf: (id) => instance.get(`/review/${id}/source-pdf`, { responseType: 'blob', timeout: 120000 }),
  compareGold: (id, file) => {
    const formData = new FormData()
    formData.append('file', file)
    return instance.post(`/review/${id}/gold-compare`, formData, { headers: { 'Content-Type': 'multipart/form-data' } })
  },
  getProgress: (reviewId) => instance.get(`/review/${reviewId}/progress`),
  cancel: (reviewId) => instance.post(`/review/${reviewId}/cancel`),
  getDashboardOverview: (params = {}) => instance.get('/review/dashboard/overview', { params }),
  getDashboardPersonal: (params = {}) => instance.get('/review/dashboard/personal', { params }),
  list: (params = {}) => instance.get('/review/', { params }),
  updateIssue: (issueId, status) => instance.put(`/review/issues/${issueId}`, { status }),
  batchJudge: (reviewId, judgments) => instance.post(`/review/${reviewId}/judge`, { judgments }),
  getReport: (id) => instance.get(`/review/${id}/report`),
  exportHtml: (id) => instance.get(`/review/${id}/export-html`, { responseType: 'blob' }),
  exportResult: (id) => instance.get(`/review/${id}/export-result`, { responseType: 'blob' }),
  getTraces: (id) => instance.get(`/review/${id}/traces`),
  getCoverage: (id) => instance.get(`/review/${id}/coverage`),
  getTerminology: (id) => instance.get(`/review/${id}/terminology`),
  getSimilarDocs: (id) => instance.get(`/review/${id}/similar-documents`),
  reindex: (id) => instance.post(`/review/${id}/reindex`),
  search: (q, limit = 10) => instance.get('/review/search', { params: { q, limit } }),
  getAggregatedReport: (id) => instance.get(`/review/${id}/aggregated-report`),
  runBatchEval: (params) => instance.post('/review/eval/batch', params, {
    headers: { 'Content-Type': 'multipart/form-data' }
  }),
  getStageDiagnostics: (id) => instance.get(`/review/${id}/stage-diagnostics`),
  getProviderStatus: () => instance.get('/review/provider-status'),
  listFalsePositiveMemory: (params = {}) => instance.get('/review/false-positive-memory', { params }),
  importSupplements: (file, batchName = '') => {
    const formData = new FormData()
    formData.append('file', file)
    if (batchName) formData.append('batch_name', batchName)
    return instance.post('/review/supplements/import', formData, { timeout: 300000, headers: { 'Content-Type': 'multipart/form-data' } })
  },
  clusterSupplements: (params = {}) => instance.get('/review/supplements/cluster', { params }),
  learningEffect: (days = 30) => instance.get('/review/supplements/learning-effect', { params: { days } }),
  convertSupplement: (id) => instance.post(`/review/supplements/${id}/convert-rule`),
  enableSupplementRule: (id) => instance.post(`/review/supplements/${id}/enable-rule`),
  disableSupplementRule: (id) => instance.post(`/review/supplements/${id}/disable-rule`),
  dismissSupplement: (id) => instance.post(`/review/supplements/${id}/dismiss`),
  deleteFalsePositiveMemory: (id) => instance.delete(`/review/false-positive-memory/${id}`),
}

export const compareAPI = {
  create: (files, asyncMode = false) => {
    const formData = new FormData()
    files.forEach((f, i) => formData.append('files', f))
    const config = { headers: { 'Content-Type': 'multipart/form-data' } }
    if (asyncMode) config.params = { async_mode: true }
    return instance.post('/compare/', formData, config)
  },
  getProgress: (groupId) => instance.get(`/compare/progress/${groupId}`),
  get: (id) => instance.get(`/compare/${id}`),
  list: () => instance.get('/compare/'),
  delete: (id) => instance.delete(`/compare/${id}`),
  getReport: (id, format) => instance.get(`/compare/${id}/report`, { params: { format } }),
  getConfig: () => instance.get('/compare/config'),
  updateConfig: (config) => instance.put('/compare/config', config),
  getPreviewInfo: (id) => instance.get(`/compare/${id}/preview/info`),
  getPreviewFileUrl: (id, side) => `/api/compare/${id}/preview/file?side=${side}`,
  getPreviewContent: (id, side, extra = {}) => instance.get(`/compare/${id}/preview/content`, {
    params: {
      side,
      highlight: extra.highlight === false ? 0 : 1,
    },
  }),
  getPreviewPage: (id, side, page, extra = {}) => instance.get(`/compare/${id}/preview/page`, {
    params: {
      side,
      page,
      highlight: extra.highlight === false ? 0 : 1,
      peer_page: extra.peerPage || 0,
    },
    responseType: 'blob',
  }),
  getPreviewAlign: (id) => instance.get(`/compare/${id}/preview/align`),
  getPreviewTextDiff: (id) => instance.get(`/compare/${id}/preview/textdiff`),
}

export const competitorAPI = {
  create: (file) => {
    const formData = new FormData()
    formData.append('file', file)
    return instance.post('/competitor/', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: 600000
    })
  },
  createFromUrl: (url) => instance.post('/competitor/url', { url }, { timeout: 120000 }),
  list: (params = {}) => instance.get('/competitor/', { params }),
  get: (id) => instance.get(`/competitor/${id}`),
  delete: (id) => instance.delete(`/competitor/${id}`),
  getReport: (id, format = 'md') => instance.get(`/competitor/${id}/report`, { params: { format } }),
  createComparison: (data) => instance.post('/competitor/compare', data, { timeout: 120000 }),
  listComparisons: (params = {}) => instance.get('/competitor/compare', { params }),
  getComparison: (id) => instance.get(`/competitor/compare/${id}`),
  deleteComparison: (id) => instance.delete(`/competitor/compare/${id}`),
}

export const rulesAPI = {
  list: () => instance.get('/rules/'),
  create: (rule) => instance.post('/rules/', rule),
  update: (id, rule) => instance.put(`/rules/${id}`, rule),
  delete: (id) => instance.delete(`/rules/${id}`),
  bulkDelete: (ids) => instance.delete('/rules/bulk', { params: { rule_ids: ids } }),
  export: () => instance.get('/rules/export', { responseType: 'blob' }),
  downloadTemplate: () => instance.get('/rules/import-template', { responseType: 'blob' }),
  importExcel: (file) => {
    const formData = new FormData()
    formData.append('file', file)
    return instance.post('/rules/import', formData, { headers: { 'Content-Type': 'multipart/form-data' } })
  }
}

export const termsAPI = {
  list: () => instance.get('/terms/'),
  create: (term) => instance.post('/terms/', term),
  update: (id, term) => instance.put(`/terms/${id}`, term),
  delete: (id) => instance.delete(`/terms/${id}`)
}

export const auditBasisAPI = {
  upload: (file) => {
    const formData = new FormData()
    formData.append('file', file)
    return instance.post('/audit_basis/upload', formData, { headers: { 'Content-Type': 'multipart/form-data' } })
  },
  list: () => instance.get('/audit_basis/'),
  get: (id) => instance.get(`/audit_basis/${id}`),
  delete: (id) => instance.delete(`/audit_basis/${id}`)
}

function createPolishAPI(prefix) {
  const api = {
    document: (id) => instance.post(`${prefix}/${id}`),
    text: ({ text, productType = '', styleGuideId = null, terminologyId = null }, config = {}) => instance.post(`${prefix}/text`, {
      text,
      product_type: productType || null,
      style_guide_id: styleGuideId,
      terminology_id: terminologyId
    }, config),
    polishWithSkill: (text, skillId = 3, styleGuideId = 1, terminologyId = null) =>
      instance.post(`${prefix}/skill`, { text, skill_id: skillId, style_guide_id: styleGuideId, terminology_id: terminologyId }),
    analyzeFile: (formData) => {
      return instance.post(`${prefix}/analyze-file`, formData)
    },
    catAnalyze: (formData) => {
      return instance.post(`${prefix}/cat/analyze`, formData, {
        headers: { 'Content-Type': 'multipart/form-data' },
        timeout: 600000
      })
    },
    catApply: (payload) => instance.post(`${prefix}/cat/apply`, payload, { timeout: 600000 }),
    downloadCatAsset: (downloadUrl, filename = 'cat_asset') => {
      return instance.get(downloadUrl.replace(/^\/api/, ''), {
        responseType: 'blob',
        transformResponse: [(data) => data]
      }).then((response) => {
        const url = window.URL.createObjectURL(new Blob([response.data]))
        const link = document.createElement('a')
        link.href = url
        link.setAttribute('download', filename)
        document.body.appendChild(link)
        link.click()
        link.remove()
        window.URL.revokeObjectURL(url)
      })
    },
    downloadCatOutput: (downloadUrl, filename = 'cat_polished.docx') => api.downloadCatAsset(downloadUrl, filename),
    getProgress: (taskId) => instance.get(`${prefix}/progress/${taskId}`),
    listPolishedDocuments: () => instance.get(`${prefix}/`),
    getPolishedDocument: (id) => instance.get(`${prefix}/${id}`),
    uploadPolishedFile: (file) => {
      const formData = new FormData()
      formData.append('file', file)
      return instance.post(`${prefix}/upload`, formData)
    },
    previewPolishedFile: (id) => instance.get(`${prefix}/${id}/preview`),
    downloadPolishedFile: (id, filename) => downloadBlob(`${prefix}/${id}/download`, filename),
    downloadPolishedReport: (id, filename = '润色报告.docx') => downloadBlob(`${prefix}/${id}/download-report`, filename),
    deletePolishedDocument: (id) => instance.delete(`${prefix}/${id}`),
    batchDeletePolishedDocuments: (ids) => instance.delete(`${prefix}/batch`, { data: { ids } }),
    submitFeedback: (originalText, polishedText, accuracy, corrections, target, terminologyFileId, sentenceFileId) =>
      instance.post(`${prefix}/feedback`, {
        original_text: originalText,
        polished_text: polishedText,
        accuracy,
        corrections,
        target,
        terminology_file_id: terminologyFileId || null,
        sentence_file_id: sentenceFileId || null
      }),
    submitDocumentFeedback: (documentId, sourceFilename, items) =>
      instance.post(`${prefix}/feedback/document`, {
        document_id: documentId || null,
        source_filename: sourceFilename || '',
        items: items || []
      }),
    getFeedbackStats: () => instance.get(`${prefix}/feedback/stats`)
  }
  return api
}

export const polishAPI = createPolishAPI('/polish')
export const polishLabAPI = createPolishAPI('/polish-lab')

polishLabAPI.listDiagnoseCandidates = (params = {}) => instance.get('/polish-lab/diagnose-candidates', { params })
polishLabAPI.importDiagnoseCandidate = (id, payload = {}) => instance.post(`/polish-lab/diagnose-candidates/${id}/import`, payload)
polishLabAPI.dismissDiagnoseCandidate = (id) => instance.post(`/polish-lab/diagnose-candidates/${id}/dismiss`)

export const notificationAPI = {
  list: (limit = 50) => instance.get('/notifications', { params: { limit } }),
  unreadCount: () => instance.get('/notifications/unread-count'),
  markRead: (id) => instance.post(`/notifications/${id}/read`),
  markAllRead: () => instance.post('/notifications/read-all')
}

export const qaAPI = {
  ask: (documentId, question) => instance.post(`/qa/${documentId}`, {}, { params: { question } }),
  askGeneral: (question, knowledgeIds = [], sessionId = null) => instance.post('/qa/general', { question, knowledge_ids: knowledgeIds, session_id: sessionId }),
  submitFeedback: (data) => instance.post('/qa/feedback', data),
  getFeedbacks: (skip = 0, limit = 50) => instance.get('/qa/feedback', { params: { skip, limit } }),
  getUnreadFeedbackCount: () => instance.get('/qa/feedback/unread-count'),
  resolveFeedback: (id) => instance.put(`/qa/feedback/${id}/resolve`),
  getSessions: (type = 'all') => instance.get('/qa/history/sessions', { params: { type } }),
  getSessionDetail: (sessionId) => instance.get(`/qa/history/sessions/${sessionId}`),
  deleteSession: (sessionId) => instance.delete(`/qa/history/sessions/${sessionId}`),
  getDashboard: (params = {}) => instance.get('/qa/dashboard', { params }),
  getInitialSuggestions: (kbIds = [], limit = 4) => instance.get('/qa/suggestions/initial', { params: { kb_ids: kbIds.join(','), limit } }),
  getSceneSources: () => instance.get('/qa/scenes/sources'),
  getCards: (params = {}) => instance.get('/qa/cards', { params }),
  createCard: (payload) => instance.post('/qa/cards', payload),
  updateCard: (cardId, payload) => instance.put(`/qa/cards/${cardId}`, payload),
  deleteCard: (cardId) => instance.delete(`/qa/cards/${cardId}`),
  reorderCards: (cardIds) => instance.put('/qa/cards/order', { card_ids: cardIds }),
}

export const manualAPI = {
  upload: (files) => {
    const fd = new FormData()
    files.forEach(f => fd.append('files', f))
    return instance.post('/manual/upload', fd)
  },
  getUploads: () => instance.get('/manual/uploads'),
  deleteUpload: (fileId) => instance.delete(`/manual/uploads/${fileId}`),
  start: (fileIds) => instance.post('/manual/start', { file_ids: fileIds }),
  ask: (sessionId, question) => instance.post('/manual/ask', { session_id: sessionId, question }),
  query: (payload) => instance.post('/manual/query', payload, { timeout: 600000 }),
  getPreviewUrl: (fileId) => `/api/manual/preview/${fileId}`,
  previewBlob: (fileId) => instance.get(`/manual/preview/${fileId}`, { responseType: 'blob' }),
  pageImage: (fileId, page) => instance.get(`/manual/page-image/${fileId}/${page}`, { responseType: 'blob' }),
  getDownloadUrl: (fileId) => `/api/manual/download/${fileId}`,
  getSessions: () => instance.get('/manual/sessions'),
  getSessionDetail: (sessionId) => instance.get(`/manual/sessions/${sessionId}`),
  deleteSession: (sessionId) => instance.delete(`/manual/sessions/${sessionId}`),
}


export const generateAPI = {
  create: (productName, productModel, docType, targetChapter) =>
    instance.post('/generate/', { product_name: productName, product_model: productModel, doc_type: docType, target_chapter: targetChapter }),
  continueText: (formData) =>
    instance.post('/generate/continue-text', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: 180000
    }),
  generateImageSteps: (formData) =>
    instance.post('/generate/image-steps', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: 240000
    }),
  templateAnalyze: (formData) =>
    instance.post('/generate/template-analyze', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: 30000
    }),
  templateStatus: (jobId) =>
    instance.get('/generate/template-status', { params: { job_id: jobId }, timeout: 10000 })
}

export const convertAPI = {
  convert: (sourceFile, targetFormat, templateFile, requirements, outputLanguage, retryFeedback, retryScreenshot, extraFiles) => {
    const formData = new FormData()
    formData.append('source_file', sourceFile)
    formData.append('target_format', targetFormat)
    if (templateFile) formData.append('template_file', templateFile)
    if (requirements) formData.append('requirements', requirements)
    if (outputLanguage) formData.append('output_language', outputLanguage)
    if (retryFeedback) formData.append('retry_feedback', retryFeedback)
    if (retryScreenshot) formData.append('retry_screenshot', retryScreenshot)
    ;(extraFiles || []).forEach((file) => formData.append('asset_files', file))
    return instance.post('/convert/', formData, { headers: { 'Content-Type': 'multipart/form-data' } })
  },
  revise: (taskId, feedback, screenshot, mode = 'patch') => {
    const formData = new FormData()
    formData.append('feedback', feedback)
    if (mode) formData.append('mode', mode)
    if (screenshot) formData.append('screenshot', screenshot)
    return instance.post(`/convert/${taskId}/revise`, formData, { headers: { 'Content-Type': 'multipart/form-data' } })
  },
  getProgress: (taskId) => instance.get(`/convert/${taskId}/progress`),
  download: (taskId) => {
    return instance.get(`/convert/${taskId}/download`, {
      responseType: 'blob',
      timeout: 120000,
      transformResponse: [(data) => data]
    })
  },
  getReport: (taskId) => instance.get(`/convert/${taskId}/report`),
  getDetail: (taskId) => instance.get(`/convert/${taskId}/detail`),
  list: (skip = 0, limit = 100) => instance.get('/convert/', { params: { skip, limit } }),
  delete: (taskId) => instance.delete(`/convert/${taskId}`)
}

export const translationAPI = {
  translate: (data) => instance.post('/translation/translate', data),
  ocrImage: (formData) => instance.post('/translation/ocr-image', formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 120000
  }),
  getProviderStatus: () => instance.get('/translation/providers/status'),
  translateFile: (formData) => instance.post('/translation/translate/file', formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 600000
  }),
  getFileStatus: (docId, params = {}) => instance.get(`/translation/translate/file/${docId}/status`, { params }),
  cancelFileTranslation: (docId) => instance.post(`/translation/translate/file/${docId}/cancel`),
  getMemoryBanks: () => instance.get('/translation/memory/banks'),
  getMemory: (skip = 0, limit = 100, keyword) => {
    const params = { skip, limit }
    if (keyword) params.keyword = keyword
    return instance.get('/translation/memory', { params })
  },
  addMemory: (data) => instance.post('/translation/memory', data),
  writeMemoryFileEntry: (data) => instance.post('/translation/memory/file-entry', data),
  deleteMemory: (id) => instance.delete(`/translation/memory/${id}`),
  getDocs: (skip = 0, limit = 100, batchId = '', completedOnly = false) => instance.get('/translation/docs', {
    params: {
      skip,
      limit,
      ...(batchId ? { batch_id: batchId } : {}),
      ...(completedOnly ? { completed_only: true } : {})
    }
  }),
  downloadTranslatedDoc: (id, filename, variant) => downloadBlob(
    `/translation/download/${id}`,
    filename,
    variant ? { params: { variant } } : {}
  ),
  downloadBilingualDoc: (id, filename, order = 'source') =>
    downloadBlob(`/translation/docs/${id}/export/bilingual`, filename, { params: { order } }),
  downloadBilingualText: (data, filename) => {
    return instance.post('/translation/export/bilingual', data, {
      responseType: 'blob',
      transformResponse: [(payload) => payload]
    }).then((response) => {
      triggerBlobDownload(response.data, filename)
      return response
    })
  },
  previewTranslatedDoc: (id, variant) => instance.get(
    `/translation/docs/${id}/preview`,
    variant ? { params: { variant } } : {}
  ),
  previewTranslatedDocRaw: (id) => instance.get(`/translation/docs/${id}/raw`, { responseType: 'blob' }),
  getSelfCheck: (id) => instance.get(`/translation/docs/${id}/self-check`),
  runSelfCheck: (id) => instance.post(`/translation/docs/${id}/self-check`, {}, { timeout: 120000 }),
  getDoc: (id) => instance.get(`/translation/docs/${id}`),
  deleteDoc: (id) => instance.delete(`/translation/docs/${id}`),
  getStats: (batchId) => instance.get('/translation/stats', {
    params: batchId ? { batch_id: batchId } : undefined
  })
}

export const knowledgeAPI = {
  getTree: () => instance.get('/knowledge/tree'),
  getFolderContent: (folderId) => instance.get(`/knowledge/folders/${folderId}`),
  createFolder: (folder) => instance.post('/knowledge/folders', folder),
  renameFolder: (folderId, data) => instance.put(`/knowledge/folders/${folderId}`, data),
  moveFolder: (folderId, data) => instance.put(`/knowledge/folders/${folderId}/move`, data),
  deleteFolder: (folderId) => instance.delete(`/knowledge/folders/${folderId}`),
  uploadFile: (folderId, file) => {
    const formData = new FormData()
    formData.append('file', file)
    return instance.post(`/knowledge/folders/${folderId}/files/upload`, formData, {
      headers: { 'Content-Type': 'multipart/form-data' }
    })
  },
  previewFile: (fileId) => instance.get(`/knowledge/files/${fileId}/preview`),
  downloadFile: (fileId, filename) => downloadBlob(`/knowledge/files/${fileId}/download`, filename),
  getFile: (fileId) => instance.get(`/knowledge/files/${fileId}`),
  moveFile: (fileId, data) => instance.put(`/knowledge/files/${fileId}/move`, data),
  deleteFile: (fileId) => instance.delete(`/knowledge/files/${fileId}`),
  getFileContent: (fileId) => instance.get(`/knowledge/files/${fileId}/content`),
  updateFileContent: (fileId, content) => instance.put(`/knowledge/files/${fileId}/content`, { content }),
  updateFilePermission: (fileId, data) => instance.put(`/knowledge/files/${fileId}/permission`, data),
  updateFolderPermission: (folderId, data) => instance.put(`/knowledge/folders/${folderId}/permission`, data),
  getFolderGrants: (folderId) => instance.get(`/knowledge/folders/${folderId}/grants`),
  updateFolderGrants: (folderId, data) => instance.put(`/knowledge/folders/${folderId}/grants`, data),
  getGrantTree: () => instance.get('/knowledge/grant-tree'),
  getUserGrants: (userId) => instance.get(`/knowledge/users/${userId}/grants`),
  updateUserGrants: (userId, data) => instance.put(`/knowledge/users/${userId}/grants`, data),
  exportSeed: () => instance.post('/knowledge/export-seed'),
  getUsageSummary: (params = {}) => instance.get('/knowledge/usage/summary', { params }),
  getUsageFileDetails: (fileId, params = {}) => instance.get(`/knowledge/usage/files/${fileId}`, { params })
}

export const docPolishAPI = {
  getStandards: () => instance.get('/doc-polish/standards'),
  detect: (formData) => instance.post('/doc-polish/detect', formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 600000
  }),
  export: (data) => instance.post('/doc-polish/export', data, {
    timeout: 600000
  })
}

export const polishStatsAPI = {
  getTextStats: () => instance.get('/polish-lab/stats/text'),
  getDocumentStats: () => instance.get('/polish-lab/stats/document'),
  getTextSessions: (params = {}) => instance.get('/polish-lab/stats/text/sessions', { params }),
  getDocumentSessions: (params = {}) => instance.get('/polish-lab/stats/document/sessions', { params }),
  getDocumentDetail: (analyzeId) => instance.get(`/polish-lab/stats/document/${analyzeId}`)
}

export const agentAPI = {
  chat: (message, history = null) => instance.post('/agent/chat', { message, history }),
  capabilities: () => instance.get('/agent/capabilities')
}
