<template>
  <div class="pdf-preview">
    <div class="pdf-toolbar">
      <div class="toolbar-left">
        <el-button
          size="small"
          :icon="ArrowLeft"
          :disabled="currentPage <= 1"
          @click="prevPage"
        />
        <span class="page-info">
          <el-input-number
            v-model="inputPage"
            :min="1"
            :max="totalPages || 1"
            size="small"
            :disabled="!totalPages"
            @change="jumpToPage"
            controls-position="right"
            style="width: 100px"
          />
          <span class="page-total">/ {{ totalPages || 0 }}</span>
        </span>
        <el-button
          size="small"
          :icon="ArrowRight"
          :disabled="currentPage >= totalPages"
          @click="nextPage"
        />
      </div>
      <div class="toolbar-center">
        <span class="file-name" :title="fileName">{{ fileName }}</span>
      </div>
      <div class="toolbar-right">
        <el-button
          size="small"
          :icon="ZoomOut"
          :disabled="loading || scale <= 0.5"
          @click="zoomOut"
        />
        <span class="scale-text">{{ Math.round(scale * 100) }}%</span>
        <el-button
          size="small"
          :icon="ZoomIn"
          :disabled="loading || scale >= 3"
          @click="zoomIn"
        />
        <el-button
          size="small"
          :disabled="loading"
          @click="fitWidth"
        >
          适应宽度
        </el-button>
      </div>
    </div>

    <div class="pdf-container" ref="containerRef">
      <div v-if="loading" class="pdf-loading">
        <el-icon class="loading-icon" :size="32"><Loading /></el-icon>
        <span>加载中...</span>
      </div>
      <div v-else-if="error" class="pdf-error">
        <el-icon :size="32" color="#f56c6c"><Warning /></el-icon>
        <span>{{ error }}</span>
      </div>
      <div v-show="!loading && !error" class="pdf-canvas-wrap" ref="canvasWrapRef">
        <canvas ref="canvasRef" class="pdf-canvas" />
        <div class="pdf-overlay-layer" ref="overlayLayerRef">
          <div
            v-for="overlay in visibleOverlays"
            :key="overlay.key"
            class="pdf-overlay-box"
            :class="`pdf-overlay-${overlay.kind || 'anchor'}`"
            :style="overlay.style"
          >
            <span v-if="overlay.label" class="pdf-overlay-label">{{ overlay.label }}</span>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, watch, nextTick } from 'vue'
import { ArrowLeft, ArrowRight, ZoomIn, ZoomOut, Loading, Warning } from '@element-plus/icons-vue'
import { instance } from '@/api'
import { ensurePromiseTry } from '@/utils/promiseTry'

let pdfjsLib = null
let workerConfigured = false

async function ensurePdfjs() {
  ensurePromiseTry()
  if (!pdfjsLib) {
    pdfjsLib = await import('pdfjs-dist')
  }
  if (!workerConfigured) {
    pdfjsLib.GlobalWorkerOptions.workerPort = new Worker(
      new URL('../pdf.worker.polyfill.js', import.meta.url),
      { type: 'module' }
    )
    workerConfigured = true
  }
  return pdfjsLib
}

const props = defineProps({
  pdfUrl: {
    type: String,
    required: true
  },
  fileName: {
    type: String,
    default: 'document.pdf'
  },
  initialPage: {
    type: Number,
    default: 1
  }
  ,
  overlays: {
    type: Array,
    default: () => []
  },
  highlightPage: {
    type: Number,
    default: 0
  }
})

const emit = defineEmits(['page-change', 'loaded'])

const containerRef = ref(null)
const canvasRef = ref(null)
const canvasWrapRef = ref(null)
const overlayLayerRef = ref(null)
const currentPage = ref(1)
const inputPage = ref(1)
const totalPages = ref(0)
const scale = ref(1.2)
const loading = ref(false)
const error = ref('')
let pdfDoc = null
let currentRenderTask = null
let renderSeq = 0
let currentViewport = null
let currentPdfPage = null
const overlayRects = ref({})

function normalizeOverlayBBox(bbox) {
  if (!Array.isArray(bbox) || bbox.length < 4) return null
  const [x0, y0, x1, y1] = bbox.slice(0, 4).map((value) => Number(value))
  if (![x0, y0, x1, y1].every(Number.isFinite)) return null
  if (x1 <= x0 || y1 <= y0) return null
  return [x0, y0, x1, y1]
}

const visibleOverlays = computed(() => {
  const items = []
  for (let index = 0; index < (props.overlays || []).length; index += 1) {
    const overlay = props.overlays[index]
    if (!overlay) continue
    if (Number(overlay.page || 0) !== Number(currentPage.value)) continue
    const box = overlayRects.value[overlay.key || index]
    if (!box) continue
    items.push({
      key: overlay.key || `overlay-${index}`,
      kind: overlay.kind || 'anchor',
      label: overlay.label || '',
      style: {
        left: `${box.left}px`,
        top: `${box.top}px`,
        width: `${box.width}px`,
        height: `${box.height}px`
      }
    })
  }
  return items
})

function buildOverlayRects(page, viewport) {
  const rects = {}
  const view = Array.isArray(page.view) && page.view.length >= 4
    ? page.view
    : [0, 0, page.getViewport({ scale: 1 }).width, page.getViewport({ scale: 1 }).height]
  const pageHeight = Math.abs((view[3] || 0) - (view[1] || 0))
  ;(props.overlays || []).forEach((overlay, index) => {
    if (!overlay || Number(overlay.page || 0) !== Number(currentPage.value)) return
    const normalized = normalizeOverlayBBox(overlay.bbox)
    if (!normalized || !pageHeight) return
    const [x0, y0, x1, y1] = normalized
    // fitz bbox 以页面左上角为原点，PDF.js 用户坐标系以左下角为原点。
    const topLeft = viewport.convertToViewportPoint(x0, pageHeight - y0)
    const bottomRight = viewport.convertToViewportPoint(x1, pageHeight - y1)
    const left = Math.min(topLeft[0], bottomRight[0])
    const top = Math.min(topLeft[1], bottomRight[1])
    const width = Math.abs(bottomRight[0] - topLeft[0])
    const height = Math.abs(bottomRight[1] - topLeft[1])
    if (width < 1 || height < 1) return
    rects[overlay.key || index] = { left, top, width, height }
  })
  return rects
}

async function loadPdf() {
  if (!props.pdfUrl) return
  loading.value = true
  error.value = ''
  try {
    const lib = await ensurePdfjs()
    if (pdfDoc) {
      try {
        await pdfDoc.destroy()
      } catch (e) {}
      pdfDoc = null
    }
    const data = await fetchPdfBytes(props.pdfUrl)
    const loadingTask = lib.getDocument({ data })
    pdfDoc = await loadingTask.promise
    totalPages.value = pdfDoc.numPages
    emit('loaded', { totalPages: totalPages.value })
    if (props.initialPage && props.initialPage <= totalPages.value) {
      currentPage.value = props.initialPage
      inputPage.value = props.initialPage
    }
    await renderPage(currentPage.value)
  } catch (e) {
    console.error('PDF load error:', e)
    error.value = 'PDF加载失败: ' + (e.message || e)
  } finally {
    loading.value = false
  }
}

function toApiPath(pdfUrl) {
  if (pdfUrl.startsWith('/api/')) return pdfUrl.slice(4)
  return pdfUrl
}

async function fetchPdfBytes(pdfUrl) {
  if (pdfUrl.startsWith('blob:') || pdfUrl.startsWith('data:')) {
    const resp = await fetch(pdfUrl)
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`)
    return await resp.arrayBuffer()
  }
  const resp = await instance.get(toApiPath(pdfUrl), { responseType: 'arraybuffer' })
  return resp.data
}

async function renderPage(pageNum, opts = {}) {
  if (!pdfDoc || !canvasRef.value) return
  const total = totalPages.value || 1
  const page = Math.max(1, Math.min(Number(pageNum) || 1, total))
  const silent = !!opts.silent
  const changed = page !== currentPage.value
  currentPage.value = page
  inputPage.value = page
  if (changed && !silent) emit('page-change', page)
  const seq = ++renderSeq
  if (currentRenderTask) {
    try {
      currentRenderTask.cancel()
    } catch (e) {}
    currentRenderTask = null
  }
  try {
    const pdfPage = await pdfDoc.getPage(page)
    if (seq !== renderSeq) return
    const viewport = pdfPage.getViewport({ scale: scale.value })
    currentPdfPage = pdfPage
    currentViewport = viewport
    overlayRects.value = buildOverlayRects(pdfPage, viewport)
    const canvas = canvasRef.value
    const context = canvas.getContext('2d')
    const dpr = window.devicePixelRatio || 1
    canvas.width = viewport.width * dpr
    canvas.height = viewport.height * dpr
    canvas.style.width = viewport.width + 'px'
    canvas.style.height = viewport.height + 'px'
    context.setTransform(dpr, 0, 0, dpr, 0, 0)
    const renderContext = {
      canvasContext: context,
      viewport: viewport
    }
    currentRenderTask = pdfPage.render(renderContext)
    await currentRenderTask.promise
  } catch (e) {
    if (e.name !== 'RenderingCancelledException') {
      console.error('Page render error:', e)
    }
  }
}

function prevPage() {
  if (currentPage.value > 1) {
    renderPage(currentPage.value - 1)
  }
}

function nextPage() {
  if (currentPage.value < totalPages.value) {
    renderPage(currentPage.value + 1)
  }
}

function jumpToPage(val) {
  const page = parseInt(val)
  if (page >= 1 && page <= totalPages.value && page !== currentPage.value) {
    renderPage(page)
  }
}

function zoomIn() {
  if (scale.value < 3) {
    scale.value = Math.min(3, scale.value + 0.2)
    renderPage(currentPage.value)
  }
}

function zoomOut() {
  if (scale.value > 0.5) {
    scale.value = Math.max(0.5, scale.value - 0.2)
    renderPage(currentPage.value)
  }
}

async function fitWidth() {
  if (!pdfDoc || !containerRef.value) return
  const page = await pdfDoc.getPage(1)
  const containerWidth = containerRef.value.clientWidth - 20
  const viewport = page.getViewport({ scale: 1 })
  const newScale = containerWidth / viewport.width
  scale.value = Math.max(0.5, Math.min(3, newScale))
  renderPage(currentPage.value)
}

function goToPage(pageNum, silent = false) {
  const page = parseInt(pageNum, 10)
  if (page >= 1 && page <= totalPages.value && page !== currentPage.value) {
    renderPage(page, { silent: !!silent })
  }
}

watch(() => props.pdfUrl, (newUrl) => {
  if (newUrl) {
    loadPdf()
  }
})

watch(
  () => [props.overlays, props.highlightPage],
  () => {
    if (!currentPdfPage || !currentViewport) return
    overlayRects.value = buildOverlayRects(currentPdfPage, currentViewport)
  },
  { deep: true }
)

watch(
  () => props.highlightPage,
  (page) => {
    const target = Number(page || 0)
    if (target > 0 && target !== currentPage.value) {
      goToPage(target)
    }
  }
)

onMounted(() => {
  if (props.pdfUrl) {
    nextTick(() => {
      loadPdf()
    })
  }
})

defineExpose({
  goToPage,
  currentPage,
  totalPages
})
</script>

<style scoped>
.pdf-preview {
  display: flex;
  flex-direction: column;
  height: 100%;
  background: #f5f7fa;
  border-radius: 8px;
  overflow: hidden;
}

.pdf-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 8px 12px;
  background: #fff;
  border-bottom: 1px solid #e4e7ed;
  flex-shrink: 0;
}

.toolbar-left,
.toolbar-right {
  display: flex;
  align-items: center;
  gap: 8px;
}

.toolbar-center {
  flex: 1;
  text-align: center;
}

.file-name {
  font-size: 13px;
  color: #606266;
  max-width: 300px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  display: inline-block;
}

.page-info {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  color: #606266;
}

.page-total {
  font-size: 13px;
  color: #909399;
}

.scale-text {
  font-size: 12px;
  color: #606266;
  min-width: 45px;
  text-align: center;
}

.pdf-container {
  flex: 1;
  overflow: auto;
  display: flex;
  justify-content: center;
  padding: 16px;
  position: relative;
}

.pdf-canvas-wrap {
  position: relative;
  display: inline-block;
  line-height: 0;
}

.pdf-canvas {
  box-shadow: 0 2px 12px rgba(0, 0, 0, 0.1);
  background: #fff;
  display: block;
}

.pdf-overlay-layer {
  position: absolute;
  inset: 0;
  pointer-events: none;
}

.pdf-overlay-box {
  position: absolute;
  border: 2px solid #f56c6c;
  background: rgba(245, 108, 108, 0.14);
  border-radius: 2px;
  box-sizing: border-box;
  box-shadow: 0 0 0 2px rgba(245, 108, 108, 0.18);
}

.pdf-overlay-box.pdf-overlay-visual {
  border-color: #409eff;
  background: rgba(64, 158, 255, 0.12);
  box-shadow: 0 0 0 2px rgba(64, 158, 255, 0.16);
}

.pdf-overlay-box.pdf-overlay-parse {
  border-color: #e6a23c;
  background: rgba(230, 162, 60, 0.14);
  box-shadow: 0 0 0 2px rgba(230, 162, 60, 0.16);
}

.pdf-overlay-label {
  position: absolute;
  left: 0;
  top: -22px;
  max-width: 240px;
  padding: 1px 6px;
  border-radius: 2px;
  background: #f56c6c;
  color: #fff;
  font-size: 11px;
  line-height: 18px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.pdf-overlay-box.pdf-overlay-visual .pdf-overlay-label {
  background: #409eff;
}

.pdf-overlay-box.pdf-overlay-parse .pdf-overlay-label {
  background: #e6a23c;
}

.pdf-loading,
.pdf-error {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  color: #909399;
  font-size: 14px;
  height: 300px;
}

.loading-icon {
  animation: rotate 1.5s linear infinite;
  color: #409eff;
}

@keyframes rotate {
  from {
    transform: rotate(0deg);
  }
  to {
    transform: rotate(360deg);
  }
}
</style>
