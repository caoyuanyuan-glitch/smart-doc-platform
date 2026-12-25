<template>
  <div class="review-container">
    <!-- 开始审核 -->
    <div v-if="currentView === 'documents'">
      <h2 class="page-title">开始审核</h2>
      <el-tabs v-model="reviewSubTab" class="review-subtabs">
        <el-tab-pane label="单文档审核" name="single">
          <div class="upload-section">
            <el-upload
              class="upload-demo"
              :http-request="uploadDocument"
              :before-upload="beforeUpload"
              accept=".pdf,.docx,.xlsx,.xls,.md,.zip,.txt,.idml"
              :auto-upload="true"
              :show-file-list="false"
            >
              <el-button type="primary">上传文档</el-button>
              <template #tip>
                <div class="upload-tip">支持 PDF、DOCX、Excel、MD、TXT、IDML 格式，单文件最大 50MB</div>
              </template>
            </el-upload>
            <div class="review-mode-toolbar">
              <span class="review-mode-label">审核模式</span>
              <el-radio-group v-model="reviewMode" size="small">
                <el-radio-button label="rule">快速审核</el-radio-button>
                <el-radio-button label="hybrid">完整审核</el-radio-button>
              </el-radio-group>
              <span class="review-mode-hint">
                {{ reviewMode === 'rule' ? '只检查规则问题，速度快。' : '规则问题 + AI 深度检查，结果更全。' }}
              </span>
            </div>
            <div v-if="reviewMode === 'hybrid'" class="review-mode-toolbar ai-model-toolbar">
              <span class="review-mode-label">AI 模型</span>
              <el-select
                v-model="selectedProvider"
                size="small"
                style="width: 280px"
                :disabled="providerLoading"
                placeholder="选择模型"
              >
                <el-option
                  v-for="m in availableModels"
                  :key="m.name"
                  :label="m.label"
                  :value="m.name"
                />
              </el-select>
              <span v-if="providerLoading" class="review-mode-hint">正在检测可用模型...</span>
              <span v-else-if="availableModels.length === 0" class="review-mode-hint" style="color: #e6a23c">
                AI 模型健康检查未通过，请检查 API Key 或服务连通性
              </span>
              <span v-else class="review-mode-hint">
                {{ `当前使用 ${selectedProviderLabel}` }}
              </span>
            </div>
            <div v-if="uploadProgress > 0 && uploadProgress < 100" class="progress-section">
              <el-progress :percentage="uploadProgress" :stroke-width="4" />
              <span class="progress-text">{{ uploadProgressText }}</span>
            </div>
          </div>

          <div class="table-section">
            <div class="table-section-head">
              <h3>文档列表</h3>
              <el-input
                v-model="documentKeyword"
                placeholder="搜索文件名 / ID"
                style="width:260px"
                clearable
              />
            </div>
            <el-table :data="filteredDocuments" border v-loading="documentsLoading">
              <template #empty>
                <el-empty v-if="!documentsLoading" description="还没有文档。上传文档后即可开始审核。" />
              </template>
              <el-table-column prop="id" label="ID" width="80" />
              <el-table-column prop="filename" label="文件名" />
              <el-table-column prop="file_type" label="类型" width="100" />
              <el-table-column prop="file_size" label="大小" width="100">
                <template #default="scope">
                  {{ formatSize(scope.row.file_size) }}
                </template>
              </el-table-column>
              <el-table-column prop="created_at" label="上传时间" width="180">
                <template #default="scope">
                  {{ formatDateTime(scope.row.created_at) }}
                </template>
              </el-table-column>
              <el-table-column label="审核状态" width="200">
                <template #default="scope">
                  <div v-if="docReviewStatus[scope.row.id]">
                    <el-progress
                      v-if="docReviewStatus[scope.row.id].progress < 100"
                      :percentage="docReviewStatus[scope.row.id].progress"
                      :text-inside="true"
                      :stroke-width="18"
                      :status="docReviewStatus[scope.row.id].status === 'failed' || docReviewStatus[scope.row.id].status === 'cancelled' ? 'exception' : ''"
                    />
                    <span style="font-size:12px;color:#666">{{ reviewStatusText(docReviewStatus[scope.row.id]) }}</span>
                  </div>
                  <span v-else style="color:#999">未审核</span>
                </template>
              </el-table-column>
              <el-table-column label="操作" min-width="460">
                <template #default="scope">
                  <el-button
                    size="small"
                    :disabled="!canStartReview(scope.row)"
                    @click="startReview(scope.row.id)"
                  >
                    {{ docReviewStatus[scope.row.id]?.status === 'running' ? '审核中...' : (docReviewStatus[scope.row.id]?.status === 'completed' ? '重新审核' : '开始审核') }}
                  </el-button>
                  <el-button
                    v-if="docReviewStatus[scope.row.id]?.status === 'running'"
                    size="small"
                    type="warning"
                    @click="stopReview(scope.row.id)"
                  >
                    停止审核
                  </el-button>
                  <el-button
                    size="small"
                    type="primary"
                    plain
                    :disabled="!docReviewStatus[scope.row.id]?.review_id || docReviewStatus[scope.row.id]?.status !== 'completed'"
                    @click="goReviewTasks"
                  >
                    去历史任务处理
                  </el-button>
                  <el-button
                    size="small"
                    type="primary"
                    plain
                    :disabled="!docReviewStatus[scope.row.id]?.review_id || docReviewStatus[scope.row.id]?.status !== 'completed'"
                    @click="openIssueDialogByDoc(scope.row.id)"
                  >查看问题</el-button>
                  <el-button
                    size="small"
                    plain
                    :disabled="!docReviewStatus[scope.row.id]?.review_id || docReviewStatus[scope.row.id]?.status !== 'completed'"
                    @click="downloadReviewResultByDoc(scope.row)"
                  >下载结果</el-button>
                  <el-button size="small" type="danger" @click="deleteDocument(scope.row.id)">删除</el-button>
                </template>
              </el-table-column>
            </el-table>
          </div>
        </el-tab-pane>

        <el-tab-pane label="对比审核" name="compare">
          <div class="upload-section compare-audit-section">
            <div class="compare-upload-grid">
              <div class="compare-upload-card">
                <div class="compare-upload-head">
                  <div class="compare-upload-title">主文档</div>
                  <el-button
                    v-if="compareMainFileList.length"
                    link
                    type="primary"
                    size="small"
                    class="compare-upload-clear"
                    :disabled="compareSubmitting"
                    @click="clearCompareMainFile"
                  >
                    清空
                  </el-button>
                </div>
                <el-upload
                  ref="compareMainUploadRef"
                  :auto-upload="false"
                  :show-file-list="true"
                  :limit="1"
                  accept=".pdf,.docx,.xlsx,.xls,.md,.zip,.txt,.idml"
                  :on-change="handleCompareMainChange"
                  :on-remove="clearCompareMainFile"
                  :on-exceed="handleCompareMainExceed"
                  :file-list="compareMainFileList"
                >
                  <el-button type="primary" plain>上传主文档</el-button>
                </el-upload>
                <div class="upload-tip">用于产出最终对比审核结果</div>
              </div>

              <div class="compare-upload-card">
                <div class="compare-upload-head">
                  <div class="compare-upload-title">参考文件</div>
                  <el-button
                    v-if="compareReferenceFileList.length"
                    link
                    type="primary"
                    size="small"
                    class="compare-upload-clear"
                    :disabled="compareSubmitting"
                    @click="clearCompareReferenceFiles"
                  >
                    清空
                  </el-button>
                </div>
                <el-upload
                  :auto-upload="false"
                  :show-file-list="true"
                  multiple
                  accept=".pdf,.docx,.xlsx,.xls,.md,.zip,.txt,.idml"
                  :on-change="handleCompareReferenceChange"
                  :on-remove="handleCompareReferenceRemove"
                  :file-list="compareReferenceFileList"
                >
                  <el-button type="primary" plain>上传参考文件</el-button>
                </el-upload>
                <div class="upload-tip">至少上传 1 个参考文件；中英各一份时自动做中英对照</div>
              </div>
            </div>

            <div class="review-mode-toolbar compare-mode-toolbar">
              <span class="review-mode-label">对比模式</span>
              <el-radio-group v-model="compareMode" size="small">
                <el-radio-button label="both">核心参数 + 主干流程</el-radio-button>
                <el-radio-button label="bilingual">中英对照</el-radio-button>
              </el-radio-group>
              <span class="review-mode-hint">
                {{ compareMode === 'bilingual'
                  ? '中文主文档 + 英文参考文档成对比对：安全警示、数值单位、图表编号、章节结构；每条差异双向举证。'
                  : '按属性-值识别参数；中英各一份时自动追加目录章节对照。' }}
              </span>
            </div>

            <div class="compare-action-row">
              <el-button type="primary" :loading="compareSubmitting" @click="startCompareAudit">开始对比审核</el-button>
              <el-button
                :disabled="compareSubmitting || (!compareMainFileList.length && !compareReferenceFileList.length && !compareResult)"
                @click="resetCompareAudit"
              >
                重置
              </el-button>
            </div>
          </div>

          <div v-if="compareResult" class="report-section compare-result-section">
            <h3 class="compare-result-title">
              对比审核结果
              <el-tag v-if="compareResult.summary?.bilingual" type="success" size="small">中英对照</el-tag>
            </h3>
            <div class="compare-summary-grid">
              <div class="compare-summary-card">
                <div class="gold-label">主文档</div>
                <div class="compare-summary-name">
                  {{ compareResult.main_document?.filename || '-' }}
                  <span v-if="compareResult.main_document?.language_label" class="compare-lang-label">
                    {{ compareResult.main_document.language_label }}
                  </span>
                </div>
              </div>
              <div class="compare-summary-card">
                <div class="gold-label">参考文件数</div>
                <div class="gold-value">{{ compareResult.summary?.reference_count || 0 }}</div>
              </div>
              <div class="compare-summary-card">
                <div class="gold-label">P0 / P1</div>
                <div class="gold-value">{{ (compareResult.summary?.p0_count || 0) }} / {{ (compareResult.summary?.p1_count || 0) }}</div>
              </div>
              <div class="compare-summary-card">
                <div class="gold-label">P2 / 一致</div>
                <div class="gold-value">{{ (compareResult.summary?.p2_count || 0) }} / {{ (compareResult.summary?.match_count || 0) }}</div>
              </div>
            </div>

            <div class="compare-result-toolbar">
              <div class="compare-result-toolbar-text">
                {{ compareResult.summary?.bilingual
                  ? '中英对照默认展示目录与章节差异；打开“显示一致项”可查看已对齐章节。'
                  : '当前默认只展示差异项，便于直接处理高优先级问题。' }}
              </div>
              <el-switch v-model="showCompareConsistent" active-text="显示一致项" inactive-text="隐藏一致项" />
              <el-radio-group v-if="compareMode === 'bilingual'" v-model="compareView" size="small" class="compare-view-switch">
                <el-radio-button label="table">明细表</el-radio-button>
                <el-radio-button label="side">并排对照</el-radio-button>
              </el-radio-group>
            </div>

            <!-- 中英并排对照：句对级展示，差异句高亮，参考平台对比模块 -->
            <div v-if="compareMode === 'bilingual' && compareView === 'side'" class="bilingual-side-by-side">
              <div class="bl-head">
                <div class="bl-col">{{ compareResult.main_document?.filename || '中文文档' }}</div>
                <div class="bl-col">{{ compareResult.reference_documents?.[0]?.filename || '英文文档' }}</div>
              </div>
              <div class="bl-body">
                <div
                  v-for="(pair, idx) in visibleSegmentPairs"
                  :key="'sp-' + idx"
                  class="bl-row"
                  :class="{ 'bl-diff': pair.status === 'diff' }"
                >
                  <div class="bl-cell">
                    <span class="bl-line">{{ pair.cn_line }}</span>
                    <span class="bl-text">{{ pair.cn }}</span>
                  </div>
                  <div class="bl-cell">
                    <span class="bl-line">{{ pair.en_line }}</span>
                    <span class="bl-text">{{ pair.en }}</span>
                  </div>
                </div>
                <el-empty v-if="!visibleSegmentPairs.length" description="未生成句对对照数据" />
              </div>
              <div class="bl-status">
                共 {{ compareResult.segment_pairs?.length || 0 }} 组句对，其中
                {{ (compareResult.segment_pairs || []).filter(p => p.status === 'diff').length }} 组存在差异；红色为差异句。
              </div>
            </div>

            <!-- 目录章节对照：both 模式自动识别中英时也会出现 -->
            <div v-if="visibleBilingualCompareRows.length" class="compare-result-block">
              <h4>目录章节对照表</h4>
              <div class="compare-table-wrap">
                <el-table :data="visibleBilingualCompareRows" border style="width: 100%" :fit="false" class="compare-diff-table">
                  <el-table-column prop="dimension" label="检查维度" width="120" fixed="left" />
                  <el-table-column prop="parameter_name" label="对照项" width="220" fixed="left" />
                  <el-table-column label="主文档内容" width="320" show-overflow-tooltip fixed="left">
                    <template #default="scope">
                      <span class="compare-main-value" v-html="renderCompareMainValue(scope.row)"></span>
                    </template>
                  </el-table-column>
                  <el-table-column
                    v-for="(column, index) in compareReferenceColumns"
                    :key="`bilingual-${column.filename || 'reference'}-${index}`"
                    :label="column.filename || `参考文件${index + 1}`"
                    width="240"
                    show-overflow-tooltip
                  >
                    <template #default="scope">
                      <span>{{ renderCompareReferenceValue(scope.row, index) }}</span>
                    </template>
                  </el-table-column>
                  <el-table-column label="异常说明 / 差异结论" width="320">
                    <template #default="scope">
                      <div class="compare-conclusion-cell">
                        <el-tag size="small" :type="compareLevelTagType(scope.row.level)">{{ scope.row.level }}</el-tag>
                        <span>{{ scope.row.conclusion }}</span>
                      </div>
                    </template>
                  </el-table-column>
                </el-table>
              </div>
            </div>

            <div class="compare-result-block" v-show="!(compareMode === 'bilingual' && compareView === 'side')">
              <h4>{{ compareMode === 'bilingual' ? '中英对照差异明细表' : '核心参数差异明细表' }}</h4>
              <div class="compare-table-wrap">
                <el-table :data="visibleParamCompareRows" border style="width: 100%" :fit="false" class="compare-diff-table">
                  <el-table-column prop="dimension" label="检查维度" width="120" fixed="left" />
                  <el-table-column prop="parameter_name" label="参数名称" width="180" fixed="left" />
                  <el-table-column label="主文档（说明书）内容" width="320" show-overflow-tooltip fixed="left">
                    <template #default="scope">
                      <span class="compare-main-value" v-html="renderCompareMainValue(scope.row)"></span>
                    </template>
                  </el-table-column>
                  <el-table-column
                    v-for="(column, index) in compareReferenceColumns"
                    :key="`${column.filename || 'reference'}-${index}`"
                    :label="column.filename || `参考文件${index + 1}`"
                    width="240"
                    show-overflow-tooltip
                  >
                    <template #default="scope">
                      <span>{{ renderCompareReferenceValue(scope.row, index) }}</span>
                    </template>
                  </el-table-column>
                  <el-table-column label="异常说明 / 差异结论" width="320">
                    <template #default="scope">
                      <div class="compare-conclusion-cell">
                        <el-tag size="small" :type="compareLevelTagType(scope.row.level)">{{ scope.row.level }}</el-tag>
                        <span>{{ scope.row.conclusion }}</span>
                      </div>
                    </template>
                  </el-table-column>
                  <el-table-column v-if="compareMode === 'bilingual'" label="双向举证" width="320" show-overflow-tooltip>
                    <template #default="scope">
                      <span>{{ scope.row.evidence || '-' }}</span>
                    </template>
                  </el-table-column>
                </el-table>
              </div>
            </div>

            <el-empty
              v-if="!visibleParamCompareRows.length && !visibleBilingualCompareRows.length"
              description="当前筛选条件下没有可展示的差异项"
            />

            <div v-if="compareResult.review_id" class="report-actions">
              <el-button type="primary" plain @click="exportReviewHtml(compareResult.review_id)">HTML报告</el-button>
              <el-button @click="goReviewTasks">查看历史任务</el-button>
            </div>
          </div>
        </el-tab-pane>

        <el-tab-pane label="文本片段审核" name="snippet">
          <div class="upload-section snippet-audit-section">
            <div class="snippet-editor-card">
              <el-input
                v-model="snippetText"
                type="textarea"
                :rows="12"
                maxlength="12000"
                show-word-limit
                placeholder="在此粘贴需要审核的句子或段落..."
              />
              <div class="upload-tip">只检查语法、拼写和术语，不会报告目录、版式、交叉引用或发布前自检问题。</div>
              <div class="review-mode-toolbar">
                <span class="review-mode-label">审核模式</span>
                <el-radio-group v-model="reviewMode" size="small">
                  <el-radio-button label="rule">快速审核</el-radio-button>
                  <el-radio-button label="hybrid">完整审核</el-radio-button>
                </el-radio-group>
                <span class="review-mode-hint">
                  {{ reviewMode === 'rule' ? '规则 + 拼写 + 术语，速度快。' : '规则问题 + AI 深度检查语法/拼写/术语。' }}
                </span>
              </div>
              <div v-if="reviewMode === 'hybrid'" class="review-mode-toolbar ai-model-toolbar">
                <span class="review-mode-label">AI 模型</span>
                <el-select
                  v-model="selectedProvider"
                  size="small"
                  style="width: 280px"
                  :disabled="providerLoading"
                  placeholder="选择模型"
                >
                  <el-option
                    v-for="m in availableModels"
                    :key="m.name"
                    :label="m.label"
                    :value="m.name"
                  />
                </el-select>
                <span v-if="providerLoading" class="review-mode-hint">正在检测可用模型...</span>
                <span v-else-if="availableModels.length === 0" class="review-mode-hint" style="color: #e6a23c">
                  AI 模型健康检查未通过，请检查 API Key 或服务连通性
                </span>
                <span v-else class="review-mode-hint">
                  {{ `当前使用 ${selectedProviderLabel}` }}
                </span>
              </div>
              <div class="snippet-actions">
                <el-button
                  type="primary"
                  :loading="snippetSubmitting"
                  :disabled="!canStartSnippetReview"
                  @click="startSnippetReview"
                >
                  {{ snippetStatus?.status === 'running' ? '审核中...' : '开始审核' }}
                </el-button>
                <el-button
                  v-if="snippetStatus?.status === 'running'"
                  type="warning"
                  @click="stopSnippetReview"
                >
                  停止审核
                </el-button>
                <el-button
                  type="primary"
                  plain
                  :disabled="snippetStatus?.status !== 'completed' || !snippetStatus?.review_id"
                  @click="openSnippetIssues"
                >
                  查看问题
                </el-button>
                <el-button
                  :disabled="snippetStatus?.status !== 'completed' || !snippetStatus?.review_id"
                  @click="goReviewTasks"
                >
                  去历史任务处理
                </el-button>
                <el-button :disabled="!canClearSnippet" @click="clearSnippetEditor">清空</el-button>
              </div>
              <div v-if="snippetStatus?.status === 'running'" class="snippet-progress">
                <el-progress
                  :percentage="snippetStatus.progress || 0"
                  :stroke-width="16"
                  :status="snippetStatus.status === 'failed' || snippetStatus.status === 'cancelled' ? 'exception' : ''"
                />
                <div class="task-progress-text">{{ reviewStatusText(snippetStatus) }}</div>
              </div>
              <div
                v-else-if="snippetStatus?.status === 'completed' || snippetStatus?.status === 'failed' || snippetStatus?.status === 'cancelled'"
                class="snippet-result"
                :class="{ 'is-error': snippetStatus.status === 'failed' || snippetStatus.status === 'cancelled' }"
              >
                {{ reviewStatusText(snippetStatus) }}
              </div>
              <div v-if="snippetStatus?.status === 'completed'" class="snippet-preview">
                <div class="snippet-preview-head">
                  <span>问题预览</span>
                  <span class="snippet-preview-count">{{ snippetPreviewError ? '加载失败' : `共 ${snippetPreviewIssues.length} 条` }}</span>
                </div>
                <el-table
                  v-if="snippetPreviewIssues.length"
                  :data="visibleSnippetPreviewIssues"
                  border
                  size="small"
                >
                  <el-table-column label="级别" width="80">
                    <template #default="scope">{{ severityLabel(scope.row.severity) }}</template>
                  </el-table-column>
                  <el-table-column prop="category" label="类别" width="120" show-overflow-tooltip />
                  <el-table-column prop="original_text" label="原文" min-width="160" show-overflow-tooltip />
                  <el-table-column prop="suggestion" label="建议" min-width="180" show-overflow-tooltip />
                </el-table>
                <div v-else-if="snippetPreviewError" class="snippet-preview-empty">
                  问题列表加载失败。
                  <el-button type="primary" text size="small" @click="retrySnippetPreviewIssues">重新加载</el-button>
                </div>
                <div v-else class="snippet-preview-empty">未发现语法、拼写或术语问题。</div>
                <div v-if="snippetPreviewIssues.length > visibleSnippetPreviewIssues.length" class="snippet-preview-more">
                  还有 {{ snippetPreviewIssues.length - visibleSnippetPreviewIssues.length }} 条，点击“查看问题”看全部。
                </div>
              </div>
            </div>
          </div>
        </el-tab-pane>
      </el-tabs>
    </div>

    <!-- 历史审核任务 - 行内展开显示报告 -->
    <div v-if="currentView === 'tasks'">
      <h2 class="page-title">历史审核任务</h2>
      <div class="table-section">
          <div class="history-toolbar">
            <el-input
              v-model="taskFilter.keyword"
              placeholder="搜索文档名 / 任务ID"
              style="width:280px"
              clearable
            />
            <el-select v-model="taskFilter.status" placeholder="状态" clearable style="width:140px">
              <el-option label="排队中" value="pending" />
              <el-option label="进行中" value="running" />
              <el-option label="已完成" value="completed" />
              <el-option label="失败" value="failed" />
              <el-option label="已停止" value="cancelled" />
            </el-select>
            <span class="history-toolbar-hint">全部审核任务都会保留。失败任务若已产出问题，仍可打开查看。</span>
          </div>
          <el-table :data="pagedReviews" border v-loading="reviewsLoading">
          <template #empty>
            <el-empty v-if="!reviewsLoading" description="还没有审核任务。上传文档并开始审核后，任务会保存在此，刷新页面后仍可查看。" />
          </template>
          <!-- 问题详情已迁移到下方弹窗 (openIssueDialog) -->
          <el-table-column prop="id" label="任务ID" width="80" />
          <el-table-column prop="document_name" label="文档名" min-width="200" show-overflow-tooltip />
          <el-table-column label="模式" width="140">
            <template #default="scope">
              {{ reviewModeLabel(scope.row.mode) }}
            </template>
          </el-table-column>
          <el-table-column prop="status" label="状态" width="90">
            <template #default="scope">
              <el-tooltip
                :disabled="!reviewFailureHint(scope.row)"
                :content="reviewFailureHint(scope.row)"
                placement="top"
              >
                <el-tag :type="scope.row.status === 'completed' ? 'success' : scope.row.status === 'failed' ? 'danger' : scope.row.status === 'cancelled' ? 'warning' : 'info'">
                  {{ scope.row.status === 'completed' ? '已完成' : scope.row.status === 'failed' ? '失败' : scope.row.status === 'cancelled' ? '已停止' : scope.row.status === 'pending' ? '排队中' : '进行中' }}
                </el-tag>
              </el-tooltip>
            </template>
          </el-table-column>
          <el-table-column label="问题数" width="170">
            <template #default="scope">
              <span>确认 {{ reviewListVisibleCount(scope.row) }}</span>
              <span style="color:#909399;margin:0 6px">/</span>
              <span>待裁定 {{ reviewListHoldCount(scope.row) }}</span>
            </template>
          </el-table-column>
          <el-table-column label="判定状态" width="260">
            <template #default="scope">
              <span v-if="judgmentStats[scope.row.id]">
                <el-tag type="success" size="small" effect="plain" style="margin-right:4px">已确认 {{ judgmentStats[scope.row.id].confirmed }}</el-tag>
                <el-tag type="info" size="small" effect="plain" style="margin-right:4px">误报 {{ judgmentStats[scope.row.id].false_positive }}</el-tag>
                <el-tag type="warning" size="small" effect="plain" style="margin-right:4px">补充 {{ judgmentStats[scope.row.id].manual }}</el-tag>
                <el-tag type="warning" size="small" effect="plain">待审 {{ judgmentStats[scope.row.id].pending }}</el-tag>
              </span>
              <span v-else style="color:#999">-</span>
            </template>
          </el-table-column>
          <el-table-column label="开始时间" width="180">
            <template #default="scope">
              {{ formatDateTime(scope.row.created_at) }}
            </template>
          </el-table-column>
          <el-table-column label="操作" width="460" fixed="right">
            <template #default="scope">
              <el-button 
                size="small" 
                type="primary" 
                :disabled="!canViewReviewIssues(scope.row)"
                @click="openIssueDialog(scope.row)"
              >
                查看问题
              </el-button>
              <el-button
                size="small"
                type="warning"
                plain
                :disabled="!canViewReviewIssues(scope.row)"
                @click="openManualIssueDialogForTask(scope.row)"
              >
                补充上报
              </el-button>
              <el-button 
                size="small" 
                :disabled="scope.row.status !== 'completed'"
                @click="batchConfirmAll(scope.row.id)"
              >
                一键确认
              </el-button>
              <el-button
                v-if="shouldShowDownloadResult(scope.row)"
                size="small"
                type="success"
                :disabled="scope.row.status !== 'completed'"
                @click="downloadReviewResult(scope.row)"
              >
                {{ resultButtonLabel(scope.row.document_file_type) }}
              </el-button>
              <el-button 
                size="small" 
                type="success" 
                plain
                :disabled="!canViewReviewIssues(scope.row)"
                @click="exportReviewHtml(scope.row.id)"
              >
                HTML报告
              </el-button>
            </template>
          </el-table-column>
        </el-table>
        <div class="table-pagination">
          <el-pagination
            v-model:current-page="taskPage"
            v-model:page-size="taskPageSize"
            :page-sizes="[10, 20, 50]"
            :total="historyReviews.length"
            layout="total, sizes, prev, pager, next"
          />
        </div>
      </div>
    </div>

    <!-- 问题详情弹窗 -->
    <el-dialog
      v-model="issueDialogVisible"
      :title="`问题详情 - 任务#${currentTaskId}`"
      :width="issuePdfPreviewVisible ? '96%' : '95%'"
      top="5vh"
      body-class="issue-detail-dialog-body"
    >
      <div class="issue-dialog-toolbar">
        <el-input v-model="issueFilter.keyword" placeholder="搜索原文 / 建议 / 规则 / 章节 / 页码" style="width:300px" clearable />
        <el-select v-model="issueFilter.category" placeholder="分类" clearable style="width:140px;margin-left:8px">
          <el-option v-for="cat in dialogCategories" :key="cat" :label="cat" :value="cat" />
        </el-select>
          <el-select v-if="issueViewTab !== 'hold'" v-model="issueFilter.status" placeholder="状态" clearable style="width:140px;margin-left:8px">
          <el-option label="待确认" value="pending" />
          <el-option label="已确认" value="confirmed" />
          <el-option label="误报" value="false_positive" />
        </el-select>
        <el-select v-model="issueFilter.severity" placeholder="严重度" clearable style="width:120px;margin-left:8px">
          <el-option label="致命" value="fatal" />
          <el-option label="严重" value="serious" />
          <el-option label="一般" value="general" />
          <el-option label="建议" value="suggestion" />
        </el-select>
        <el-select v-model="issueFilter.source" placeholder="来源" clearable style="width:120px;margin-left:8px">
          <el-option
            v-for="src in dialogSources"
            :key="src"
            :label="sourceLabel(src)"
            :value="src"
          />
        </el-select>
        <el-button size="small" type="info" plain style="margin-left:8px" @click="showAuditTraces = !showAuditTraces">
          {{ showAuditTraces ? '隐藏AI追踪' : 'AI调用追踪' }}
          <el-badge v-if="auditTraces.length > 0 && !showAuditTraces" :value="auditTraces.length" class="trace-badge" />
        </el-button>
        <span style="margin-left:auto">
          <el-button
            v-if="currentReviewIsPdf"
            size="small"
            :type="issuePdfPreviewVisible ? 'primary' : 'info'"
            plain
            @click="toggleIssuePdfPreview"
          >
            {{ issuePdfPreviewVisible ? '隐藏 PDF 定位' : 'PDF 定位' }}
          </el-button>
          <el-button size="small" type="info" plain :disabled="!currentTaskId" @click="openParsedTextDialog">查看解析文本</el-button>
          <el-button size="small" type="info" plain :disabled="!currentTaskId" @click="compareGoldAnswer">对比标准答案</el-button>
          <el-button size="small" type="warning" plain @click="openManualIssueDialog">补充上报</el-button>
          <el-button size="small" type="success" plain :disabled="!currentTaskId" @click="batchConfirmAll(currentTaskId)">确认全部待审</el-button>
          <el-button size="small" @click="batchSetStatus('confirmed')">批量确认</el-button>
          <el-button size="small" @click="batchSetStatus('false_positive')">批量标记误报</el-button>
        </span>
      </div>

      <!-- AI调用追踪面板 -->
      <el-card v-if="showAuditTraces" class="audit-trace-panel" shadow="never">
        <template #header>
          <div class="trace-panel-header">
            <span>AI审核调用追踪</span>
            <el-tag size="small" type="info">{{ auditTraces.length }} 次调用</el-tag>
            <span v-if="auditTraces.length > 0" style="margin-left:12px;font-size:12px;color:#888">
              总Token: {{ totalTraceTokens.toLocaleString() }} | 
              总延迟: {{ totalTraceLatency }}ms | 
              Provider: {{ traceProviders.join(', ') }}
            </span>
          </div>
        </template>
        <div v-if="auditTraces.length === 0" style="text-align:center;color:#999;padding:20px">
          暂无AI调用记录（可能为纯规则审核或审核尚未完成）
        </div>
        <el-table v-else :data="auditTraces" border size="small" max-height="300">
          <el-table-column prop="chunk_index" label="分块" width="70" />
          <el-table-column prop="chunk_size" label="块大小" width="90">
            <template #default="scope">
              {{ scope.row.chunk_size ? scope.row.chunk_size.toLocaleString() : '-' }}
            </template>
          </el-table-column>
          <el-table-column prop="provider" label="Provider" width="100">
            <template #default="scope">
              <el-tag size="small" :type="providerTagType(scope.row.provider)">{{ scope.row.provider }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="model" label="模型" min-width="140" show-overflow-tooltip />
          <el-table-column label="Token" width="140">
            <template #default="scope">
              <span style="font-size:12px">
                P:{{ scope.row.prompt_tokens?.toLocaleString() || 0 }}
                C:{{ scope.row.completion_tokens?.toLocaleString() || 0 }}
              </span>
            </template>
          </el-table-column>
          <el-table-column prop="total_tokens" label="总计" width="80">
            <template #default="scope">
              {{ scope.row.total_tokens?.toLocaleString() || 0 }}
            </template>
          </el-table-column>
          <el-table-column label="延迟" width="90">
            <template #default="scope">
              <span :style="{ color: scope.row.latency_ms > 30000 ? '#f56c6c' : '#67c23a' }">
                {{ formatLatency(scope.row.latency_ms) }}
              </span>
            </template>
          </el-table-column>
          <el-table-column prop="status" label="状态" width="90">
            <template #default="scope">
              <el-tag size="small" :type="traceStatusTagType(scope.row.status)">
                {{ traceStatusLabel(scope.row.status) }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="parsed_issue_count" label="检出" width="70" />
          <el-table-column prop="error_message" label="备注" min-width="120" show-overflow-tooltip>
            <template #default="scope">
              <span v-if="scope.row.error_message" style="color:#f56c6c;font-size:12px">{{ scope.row.error_message }}</span>
              <span v-else style="color:#ccc">-</span>
            </template>
          </el-table-column>
        </el-table>
      </el-card>

      <!-- 审核覆盖率统计 -->
      <el-card v-if="coverageData" class="coverage-card" shadow="hover">
        <template #header>
          <div class="card-header">
            <span>审核覆盖率统计</span>
            <el-tag :type="coverageQualityType(coverageData.quality_score)" size="small" effect="dark">
              质量评分 {{ coverageData.quality_score }}
            </el-tag>
            <el-button size="small" type="text" style="margin-left:8px" @click="showCoverage = !showCoverage">
              {{ showCoverage ? '收起' : '展开详情' }}
            </el-button>
          </div>
        </template>
        <!-- 概要 -->
        <div class="coverage-summary">
          <div class="coverage-item">
            <span class="coverage-label">检出问题</span>
            <span class="coverage-value">{{ coverageData.total_issues }}</span>
          </div>
          <div class="coverage-item">
            <span class="coverage-label">规则覆盖</span>
            <span class="coverage-value">{{ coverageData.rules_triggered }}/{{ coverageData.total_available_rules }} ({{ coverageData.rule_coverage_pct }}%)</span>
          </div>
          <div class="coverage-item">
            <span class="coverage-label">AI调用</span>
            <span class="coverage-value">{{ coverageData.ai_stats?.total_traces || 0 }} 次</span>
          </div>
          <div class="coverage-item">
            <span class="coverage-label">Token消耗</span>
            <span class="coverage-value">{{ (coverageData.ai_stats?.total_tokens || 0).toLocaleString() }}</span>
          </div>
        </div>

        <!-- 详情 -->
        <div v-if="showCoverage" class="coverage-detail">
          <!-- 严重度分布 -->
          <div class="coverage-section">
            <h4>严重度分布</h4>
            <div class="severity-bars">
              <div v-for="(count, sev) in coverageData.severity_distribution" :key="sev" class="severity-bar-row">
                <span class="severity-bar-label">{{ severityLabelCN(sev) }}</span>
                <el-progress
                  :percentage="Math.round(count / coverageData.total_issues * 100)"
                  :color="severityColor(sev)"
                  :stroke-width="18"
                  style="flex:1; margin: 0 12px"
                >
                  <span style="font-size:12px">{{ count }}</span>
                </el-progress>
              </div>
            </div>
          </div>

          <!-- 类别分布 -->
          <div class="coverage-section" v-if="Object.keys(coverageData.category_distribution || {}).length > 0">
            <h4>问题类别分布</h4>
            <div style="display:flex;flex-wrap:wrap;gap:8px">
              <el-tag
                v-for="(count, cat) in coverageData.category_distribution"
                :key="cat"
                size="small"
                :type="cat === '术语' ? 'danger' : cat === '合规' ? 'warning' : 'info'"
              >
                {{ cat }}: {{ count }}
              </el-tag>
            </div>
          </div>

          <!-- Top 规则命中 -->
          <div class="coverage-section" v-if="Object.keys(coverageData.rule_hits || {}).length > 0">
            <h4>规则命中 Top 10</h4>
            <div style="display:flex;flex-direction:column;gap:4px;font-size:12px">
              <div v-for="([rule, count], idx) in topRuleHits" :key="rule" style="display:flex;align-items:center">
                <span style="width:24px;color:#999">{{ idx + 1 }}</span>
                <span style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">{{ rule }}</span>
                <el-tag size="small" type="primary">{{ count }}次</el-tag>
              </div>
            </div>
          </div>

          <!-- AI统计 -->
          <div class="coverage-section" v-if="coverageData.ai_stats?.total_traces > 0">
            <h4>AI调用统计</h4>
            <div style="display:flex;gap:16px;flex-wrap:wrap;font-size:13px">
              <span>总Token: <b>{{ (coverageData.ai_stats.total_tokens || 0).toLocaleString() }}</b></span>
              <span>总延迟: <b>{{ formatLatency(coverageData.ai_stats.total_latency_ms) }}</b></span>
              <span>平均延迟: <b>{{ formatLatency(coverageData.ai_stats.avg_latency_ms) }}</b></span>
              <span v-if="coverageData.ai_stats.provider_distribution">
                Provider: 
                <el-tag v-for="(c, p) in coverageData.ai_stats.provider_distribution" :key="p" size="small" style="margin-left:4px">
                  {{ p }} ×{{ c }}
                </el-tag>
              </span>
            </div>
          </div>
        </div>
      </el-card>

      <!-- 术语匹配率分析面板 -->
      <el-card v-if="terminologyData && !terminologyUnavailable" class="terminology-card" shadow="hover" style="margin-bottom:12px">
        <template #header>
          <div style="display:flex;justify-content:space-between;align-items:center">
            <div>
              <span style="font-weight:600">术语库匹配率分析</span>
              <el-tag v-if="terminologyUnavailable" type="info" size="small" effect="plain" style="margin-left:8px">
                未启用
              </el-tag>
              <el-tag v-else :type="terminologyQualityType(terminologyData.summary?.quality_score)" size="small" effect="dark" style="margin-left:8px">
                {{ terminologyData.summary?.quality_score || 0 }} 分
              </el-tag>
            </div>
            <div>
              <el-button size="small" @click="terminologyData = null" circle>✕</el-button>
            </div>
          </div>
        </template>

        <el-alert
          v-if="terminologyUnavailable"
          :title="terminologyUnavailableMessage"
          type="info"
          show-icon
          :closable="false"
          style="margin-bottom:12px"
        />

        <div v-if="!terminologyUnavailable && terminologyData.distribution" class="match-distribution">
          <div class="dist-title">匹配率分布</div>
          <div class="dist-bars">
            <div class="dist-bar" v-for="item in terminologyDistItems" :key="item.key">
              <div class="dist-label">{{ item.label }}</div>
              <div class="dist-track">
                <div class="dist-fill" :style="{width: item.pct + '%', background: item.color}"></div>
              </div>
              <div class="dist-count">
                <b :style="{color: item.color}">{{ item.value }}</b>
                <span style="font-size:11px;color:#909399;margin-left:2px">({{ item.pct }}%)</span>
              </div>
            </div>
          </div>
        </div>

        <el-divider v-if="!terminologyUnavailable" style="margin:12px 0" />

        <div v-if="!terminologyUnavailable" style="display:flex;gap:20px;flex-wrap:wrap">
          <div class="term-stat-item">
            <div class="term-stat-label">术语库总量</div>
            <div class="term-stat-value">{{ terminologyData.summary?.total_terms_in_db || 0 }}</div>
          </div>
          <div class="term-stat-item">
            <div class="term-stat-label">文档命中</div>
            <div class="term-stat-value" style="color:#67c23a">{{ terminologyData.summary?.terms_found || 0 }}</div>
          </div>
          <div class="term-stat-item">
            <div class="term-stat-label">未命中术语</div>
            <div class="term-stat-value" style="color:#e6a23c">{{ terminologyData.summary?.terms_not_found || 0 }}</div>
          </div>
          <div class="term-stat-item">
            <div class="term-stat-label">匹配总数</div>
            <div class="term-stat-value">{{ terminologyData.distribution?.total_occurrences || 0 }}</div>
          </div>
          <div class="term-stat-item">
            <div class="term-stat-label">匹配率</div>
            <div class="term-stat-value" :style="{color: terminologyData.distribution?.match_rate > 60 ? '#67c23a' : '#e6a23c'}">
              {{ terminologyData.distribution?.match_rate || 0 }}%
            </div>
          </div>
        </div>

        <div v-if="!terminologyUnavailable && terminologyData.matches?.length > 0" style="margin-top:11px">
          <div style="font-size:13px;font-weight:600;margin-bottom:6px;color:#606266">
            术语匹配详情 ({{ terminologyData.matches.length }} 条)
          </div>
          <el-table :data="terminologyData.matches.slice(0,20)" size="small" max-height="240" border>
            <el-table-column prop="non_standard" label="非规范术语" width="160" />
            <el-table-column prop="standard" label="规范术语" width="160" />
            <el-table-column prop="category" label="分类" width="100" />
            <el-table-column prop="match_type" label="匹配类型" width="110">
              <template #default="{ row }">
                <el-tag :type="matchTypeTag(row.match_type)" size="small">
                  {{ matchTypeLabel(row.match_type) }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="match_score" label="得分" width="70" align="center">
              <template #default="{ row }">
                <span :style="{color: row.match_score >= 85 ? '#67c23a' : row.match_score >= 50 ? '#e6a23c' : '#f56c6c', fontWeight:'bold'}">
                  {{ row.match_score }}
                </span>
              </template>
            </el-table-column>
            <el-table-column prop="suggestion" label="建议" min-width="200" show-overflow-tooltip />
          </el-table>
        </div>

        <div v-if="!terminologyUnavailable && terminologyData.unmatched_terms?.length > 0" style="margin-top:11px">
          <div style="font-size:12px;color:#909399;margin-bottom:4px">
            未在文档中出现的术语 ({{ terminologyData.unmatched_terms.length }} 条)
          </div>
          <div style="display:flex;flex-wrap:wrap;gap:4px">
            <el-tag v-for="t in terminologyData.unmatched_terms.slice(0,30)" :key="t.id" size="small" type="info">
              {{ t.non_standard }} → {{ t.standard }}
            </el-tag>
          </div>
        </div>
      </el-card>

      <el-card v-if="reviewObservations.length" class="observation-card" shadow="never" style="margin-bottom:12px">
        <template #header>
          <span style="font-weight:600">整体观察</span>
          <el-tag size="small" type="info" style="margin-left:8px">{{ reviewObservations.length }}</el-tag>
        </template>
        <div v-for="(item, index) in reviewObservations" :key="item.title + index" class="observation-item">
          <div class="observation-title">
            {{ item.title }}
            <el-tag v-if="item.severity" size="small" :type="severityTagType(item.severity)" effect="plain" style="margin-left:8px">
              {{ severityLabel(item.severity) }}
            </el-tag>
            <el-tag v-if="item.category" size="small" type="info" effect="plain" style="margin-left:6px">{{ item.category }}</el-tag>
          </div>
          <div v-if="observationExtra(item)" class="observation-desc">{{ observationExtra(item) }}</div>
        </div>
      </el-card>

      <el-tabs v-model="issueViewTab" class="issue-view-tabs">
        <el-tab-pane :label="`确认清单 ${visibleIssueCount}`" name="visible" />
        <el-tab-pane :label="`待裁定 ${holdIssueCount}`" name="hold" />
      </el-tabs>

      <div v-if="issueViewTab === 'hold' && holdDialogGroups.length" class="hold-category-summary">
        <el-tag
          v-for="group in holdDialogGroups"
          :key="group.category"
          size="small"
          type="warning"
          effect="plain"
        >
          {{ group.category }} {{ group.count }}
        </el-tag>
      </div>

      <el-alert
        v-if="issueViewTab !== 'hold' && suspectedFalsePositiveCount"
        class="suspected-fp-alert"
        type="info"
        :closable="false"
        show-icon
        style="margin-bottom:12px"
      >
        <template #title>
          {{ hideSuspectedFalsePositives ? `已折叠 ${suspectedFalsePositiveCount} 条疑似误报` : `正在显示 ${suspectedFalsePositiveCount} 条疑似误报` }}
          <el-button size="small" text type="primary" @click="hideSuspectedFalsePositives = !hideSuspectedFalsePositives">
            {{ hideSuspectedFalsePositives ? '展开' : '折叠' }}
          </el-button>
        </template>
      </el-alert>

      <div class="issue-detail-layout" :class="{ 'with-pdf': issuePdfPreviewVisible }">
      <div class="issue-detail-list">
      <el-table
        :data="pagedDialogIssues"
        border
        height="60vh"
        @selection-change="onIssueSelectionChange"
        @row-click="onIssueRowClick"
        :row-class-name="issueRowClassName"
        ref="issueTableRef"
        row-key="id"
        class="issue-detail-table"
      >
        <el-table-column type="selection" width="48" />
        <el-table-column label="ID" width="70">
          <template #default="scope">
            {{ formatIssueDisplayId(scope.$index) }}
          </template>
        </el-table-column>
        <el-table-column v-if="currentReviewIsPdf" label="定位" width="92">
          <template #default="scope">
            <el-button
              v-if="issuePageNumber(scope.row)"
              size="small"
              type="primary"
              link
              @click.stop="focusIssueOnPdf(scope.row)"
            >
              {{ issuePageLabel(scope.row) }}
              <span v-if="issueHasBBox(scope.row)"> · 框选</span>
            </el-button>
            <span v-else class="locate-muted">无页码</span>
          </template>
        </el-table-column>
        <el-table-column prop="severity" label="级别" width="150">
          <template #default="scope">
            <el-tag size="small" :type="severityTagType(scope.row.severity)" effect="plain">
              {{ severityLabel(scope.row.severity) }}
            </el-tag>
            <div class="issue-flag-row">
              <el-tag v-if="issueVisibility(scope.row) === 'hold'" size="small" type="warning" effect="dark">待裁定 HOLD</el-tag>
              <el-tag v-if="issueHasFlag(scope.row, 'needs_human_review')" size="small" type="warning" effect="plain">需人工确认</el-tag>
              <el-tag v-if="issueHasFlag(scope.row, 'possible_false_positive')" size="small" type="info" effect="plain">疑似误报</el-tag>
              <el-tag v-if="issueHasFlag(scope.row, 'model_disagreement')" size="small" type="warning" effect="dark">模型分歧</el-tag>
              <el-tag v-if="issueOccurrenceCount(scope.row)" size="small" type="primary" effect="plain">{{ issueOccurrenceCount(scope.row) }} 处</el-tag>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="模型" width="110" v-if="showProviderColumn">
          <template #default="scope">
            <div class="provider-tags">
              <template v-if="scope.row.providers">
                <el-tag
                  v-for="p in parseProviders(scope.row.providers)"
                  :key="p"
                  size="small"
                  :type="providerTagType(p)"
                  effect="plain"
                  class="provider-tag-item"
                >
                  {{ providerDisplayName(p) }}
                </el-tag>
                <el-tooltip v-if="parseProviders(scope.row.providers).length > 1"
                  content="多模型交叉验证，置信度更高" placement="top">
                  <el-tag size="small" type="success" effect="dark" class="provider-tag-item">
                    ✓{{ parseProviders(scope.row.providers).length }}
                  </el-tag>
                </el-tooltip>
              </template>
              <span v-else style="color:#999;font-size:11px">-</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column prop="category" label="分类" width="140">
          <template #default="scope">
            <div>{{ scope.row.category || '-' }}</div>
            <div v-if="scope.row.rule" class="issue-rule-id">{{ scope.row.rule }}</div>
          </template>
        </el-table-column>
        <el-table-column label="章节名称" width="180" show-overflow-tooltip>
          <template #default="scope">
            {{ issueChapterLabel(scope.row) }}
          </template>
        </el-table-column>
        <el-table-column label="原文" min-width="450">
          <template #default="scope">
            <span class="context-cell" v-html="renderIssueOriginalCell(scope.row, currentTaskMode)"></span>
            <div v-if="issueClusterHint(scope.row)" class="cluster-hint">{{ issueClusterHint(scope.row) }}</div>
          </template>
        </el-table-column>
        <el-table-column label="建议" min-width="340" class-name="suggestion-column">
          <template #default="scope">
            <div class="suggestion-wrap">
              <div v-if="issueSuggestionOverview(scope.row)" class="suggestion-overview">{{ issueSuggestionOverview(scope.row) }}</div>
              <div v-if="issueSuggestionDetail(scope.row)" class="suggestion-detail">{{ issueSuggestionDetail(scope.row) }}</div>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="处理" min-width="220">
          <template #default="scope">
            <div class="issue-action-cell">
              <div class="issue-inline-actions">
                <el-button size="small" type="success" @click="judgeSingle(scope.row, 'confirmed')">确认</el-button>
                <el-button size="small" type="danger" plain @click="judgeSingle(scope.row, 'false_positive')">误报</el-button>
                <el-tooltip content="仅将当前筛选结果中规则、分类、建议完全一致的待审问题一并标记为误报" placement="top">
                  <el-button size="small" type="warning" plain @click="markSimilarIssuesFalsePositive(scope.row)">同类误报</el-button>
                </el-tooltip>
                <el-button size="small" type="primary" plain @click="openTransferRuleDialog(scope.row)">转规则库</el-button>
              </div>
            </div>
          </template>
        </el-table-column>
      </el-table>
      </div>
      <div v-if="issuePdfPreviewVisible" class="issue-detail-pdf">
        <div class="issue-pdf-toolbar">
          <span class="issue-pdf-title">
            {{ issuePdfSourceName || '原始 PDF' }}
            <el-tag v-if="issuePdfSourceLoading" size="small" type="info" effect="plain">加载中</el-tag>
            <el-tag v-else-if="issuePdfSourceError" size="small" type="danger" effect="plain">{{ issuePdfSourceError }}</el-tag>
          </span>
          <span class="issue-pdf-hint">点击左侧「定位」跳转到对应页面并框选</span>
        </div>
        <div class="issue-pdf-frame">
          <PdfPreview
            v-if="issuePdfPreviewVisible && issuePdfSourceUrl && !issuePdfSourceError"
            ref="issuePdfPreviewRef"
            :pdf-url="issuePdfSourceUrl"
            :file-name="issuePdfSourceName || 'document.pdf'"
            :initial-page="issuePdfHighlightPage || 1"
            :highlight-page="issuePdfHighlightPage"
            :overlays="issuePdfOverlays"
            @loaded="onIssuePdfLoaded"
          />
          <el-empty v-else-if="!issuePdfSourceLoading" description="未找到可预览的 PDF" :image-size="72" />
        </div>
      </div>
      </div>
      <div class="dialog-footer">
        <span>共 {{ filteredDialogIssues.length }} 条<span v-if="filteredDialogExcelRowCount">，涉及 {{ filteredDialogExcelRowCount }} 行</span> (已选 {{ selectedIssueIds.length }} 条)</span>
        <el-pagination
          v-model:current-page="issuePage"
          v-model:page-size="issuePageSize"
          :page-sizes="[20, 50, 100]"
          :total="filteredDialogIssues.length"
          layout="sizes, prev, pager, next"
        />
        <el-button type="primary" plain @click="exportFilteredIssuesCsv">导出当前筛选</el-button>
        <el-button @click="issueDialogVisible = false">关闭</el-button>
      </div>
    </el-dialog>

    <el-dialog v-model="manualIssueDialogVisible" title="补充上报漏检问题" width="620px">
      <el-form :model="manualIssueForm" label-width="90px">
        <el-form-item label="严重度">
          <el-select v-model="manualIssueForm.severity" style="width: 180px">
            <el-option label="致命" value="fatal" />
            <el-option label="严重" value="serious" />
            <el-option label="一般" value="general" />
            <el-option label="建议" value="suggestion" />
          </el-select>
        </el-form-item>
        <el-form-item label="分类">
          <el-input v-model="manualIssueForm.category" placeholder="如：拼写/用词、格式规范、术语一致性" />
        </el-form-item>
        <el-form-item label="章节位置">
          <el-input v-model="manualIssueForm.chapter" placeholder="如：3.2 Storage Conditions" />
        </el-form-item>
        <el-form-item label="问题原文" required>
          <el-input v-model="manualIssueForm.original_text" type="textarea" :rows="2" placeholder="填写平台漏检的原文片段" />
        </el-form-item>
        <el-form-item label="修改建议">
          <el-input v-model="manualIssueForm.suggestion" type="textarea" :rows="2" placeholder="填写建议修改结果" />
        </el-form-item>
        <el-form-item label="问题说明">
          <el-input v-model="manualIssueForm.description" type="textarea" :rows="3" placeholder="说明为什么需要补充上报" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="manualIssueDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="manualIssueSaving" @click="saveManualIssue">保存</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="parsedTextDialogVisible" title="平台解析文本" width="80%" top="6vh">
      <div v-loading="parsedTextLoading">
        <div v-if="parsedTextMeta" class="parsed-text-meta">
          <el-tag size="small" effect="plain">{{ parsedTextMeta.filename }}</el-tag>
          <el-tag size="small" effect="plain">字符 {{ parsedTextMeta.char_count }}</el-tag>
          <el-tag size="small" effect="plain">词数 {{ parsedTextMeta.word_count }}</el-tag>
          <el-tag v-if="parsedTextMeta.page_count" size="small" effect="plain">页数 {{ parsedTextMeta.page_count }}</el-tag>
        </div>
        <el-input v-model="parsedTextContent" type="textarea" :rows="22" readonly />
      </div>
    </el-dialog>

    <el-dialog v-model="goldCompareDialogVisible" title="标准答案对比" width="90%" top="5vh">
      <div v-loading="goldCompareLoading">
        <div v-if="goldCompareResult" class="gold-summary-grid">
          <div class="gold-summary-card"><div class="gold-label">标准答案</div><div class="gold-value">{{ goldCompareResult.gold_count }}</div></div>
          <div class="gold-summary-card"><div class="gold-label">平台检出</div><div class="gold-value">{{ goldCompareResult.platform_count }}</div></div>
          <div class="gold-summary-card"><div class="gold-label">TP</div><div class="gold-value">{{ goldCompareResult.tp }}</div></div>
          <div class="gold-summary-card"><div class="gold-label">FP</div><div class="gold-value">{{ goldCompareResult.fp }}</div></div>
          <div class="gold-summary-card"><div class="gold-label">FN</div><div class="gold-value">{{ goldCompareResult.fn }}</div></div>
          <div class="gold-summary-card"><div class="gold-label">检出率</div><div class="gold-value">{{ percentText(goldCompareResult.recall) }}</div></div>
          <div class="gold-summary-card"><div class="gold-label">准确率</div><div class="gold-value">{{ percentText(goldCompareResult.precision) }}</div></div>
          <div class="gold-summary-card"><div class="gold-label">原文不存在</div><div class="gold-value">{{ goldCompareResult.missing_in_parsed_text_count }}</div></div>
        </div>
        <el-alert
          v-if="goldCompareResult && goldCompareResult.missing_in_parsed_text_count > 0"
          type="warning"
          show-icon
          :closable="false"
          title="部分标准答案错误原文不存在于平台解析文本中，这类项应先排查 PDF 解析输入，再判断规则漏检。"
          style="margin: 12px 0"
        />
        <el-tabs v-if="goldCompareResult" class="gold-tabs">
          <el-tab-pane :label="`漏检 ${goldCompareResult.missed.length}`">
            <el-table :data="goldCompareResult.missed" border height="360" size="small">
              <el-table-column prop="index" label="序号" width="70" />
              <el-table-column prop="location" label="位置" width="180" show-overflow-tooltip />
              <el-table-column prop="wrong_text" label="错误内容" min-width="150" show-overflow-tooltip />
              <el-table-column prop="correct_text" label="正确内容" min-width="150" show-overflow-tooltip />
              <el-table-column prop="issue_type" label="问题类型" width="120" />
              <el-table-column label="错误原文存在" width="120">
                <template #default="scope">
                  <el-tag size="small" :type="scope.row.wrong_text_exists_in_parsed_text ? 'success' : 'warning'">
                    {{ scope.row.wrong_text_exists_in_parsed_text ? '存在' : '不存在' }}
                  </el-tag>
                </template>
              </el-table-column>
              <el-table-column prop="note" label="备注" min-width="180" show-overflow-tooltip />
            </el-table>
          </el-tab-pane>
          <el-tab-pane :label="`误报 ${goldCompareResult.false_positive.length}`">
            <el-table :data="goldCompareResult.false_positive" border height="360" size="small">
              <el-table-column prop="rule" label="规则" width="110" />
              <el-table-column prop="category" label="分类" width="120" />
              <el-table-column prop="original_text" label="原文" min-width="180" show-overflow-tooltip />
              <el-table-column prop="suggestion" label="建议" min-width="220" show-overflow-tooltip />
              <el-table-column prop="description" label="说明" min-width="220" show-overflow-tooltip />
            </el-table>
          </el-tab-pane>
          <el-tab-pane :label="`命中 ${goldCompareResult.matches.length}`">
            <el-table :data="goldCompareResult.matches" border height="360" size="small">
              <el-table-column label="标准错误" min-width="180">
                <template #default="scope">{{ scope.row.gold?.wrong_text }}</template>
              </el-table-column>
              <el-table-column label="平台命中" min-width="220">
                <template #default="scope">{{ scope.row.issues?.map(item => item.original_text).join('；') }}</template>
              </el-table-column>
            </el-table>
          </el-tab-pane>
        </el-tabs>
      </div>
    </el-dialog>

    <el-dialog v-model="transferRuleDialogVisible" title="转入规则库" width="620px">
      <el-form :model="transferRuleForm" label-width="90px">
        <el-form-item label="规则编号">
          <el-input v-model="transferRuleForm.rule_no" placeholder="如：R001" />
        </el-form-item>
        <el-form-item label="分类">
          <el-input v-model="transferRuleForm.category" placeholder="如：拼写" />
        </el-form-item>
        <el-form-item label="规则描述">
          <el-input v-model="transferRuleForm.description" type="textarea" :rows="2" placeholder="规则描述" />
        </el-form-item>
        <el-form-item label="正则">
          <el-input v-model="transferRuleForm.regex" placeholder="正则表达式" />
        </el-form-item>
        <el-form-item label="示例">
          <el-input v-model="transferRuleForm.example" type="textarea" :rows="2" placeholder="示例文本" />
        </el-form-item>
        <el-form-item label="建议">
          <el-input v-model="transferRuleForm.suggestion" type="textarea" :rows="2" placeholder="修改建议" />
        </el-form-item>
        <el-form-item label="审核依据">
          <el-input v-model="transferRuleForm.audit_basis" placeholder="审核依据来源" />
        </el-form-item>
        <el-form-item label="语言">
          <el-select v-model="transferRuleForm.language" placeholder="请选择语言">
            <el-option label="中英通用" value="both" />
            <el-option label="中文" value="cn" />
            <el-option label="英文" value="en" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="transferRuleDialogVisible = false">取消</el-button>
        <el-button type="primary" @click="saveTransferredRule">保存到规则库</el-button>
      </template>
    </el-dialog>

    <!-- 规则管理 -->
    <div v-if="currentView === 'rules'">
      <h2 class="page-title">规则管理</h2>
      <div class="table-section">
        <div class="table-header-actions">
          <el-button type="primary" @click="openRuleDialog">添加规则</el-button>
          <el-button @click="exportRules">导出规则库</el-button>
          <el-button @click="downloadRulesTemplate">下载导入模板</el-button>
          <el-upload
            class="upload-btn"
            :show-file-list="false"
            :auto-upload="false"
            :on-change="handleRulesFileChange"
            accept=".xlsx"
          >
            <el-button>导入规则库</el-button>
          </el-upload>
          <el-button v-if="selectedRules.length > 0" type="danger" @click="batchDeleteRules">批量删除</el-button>
        </div>
        <el-table 
          :data="rules" 
          border 
          :default-sort="{prop: 'rule_no', order: 'ascending'}"
          @selection-change="onRuleSelectionChange"
          @sort-change="handleSortChange"
        >
          <el-table-column type="selection" width="55" />
          <el-table-column 
            prop="rule_no" 
            label="规则编号" 
            width="100"
            sortable="custom"
          />
          <el-table-column prop="category" label="分类" width="120" />
          <el-table-column prop="description" label="规则描述" />
          <el-table-column prop="regex" label="正则" width="200" />
          <el-table-column prop="example" label="示例" width="160" />
          <el-table-column prop="suggestion" label="建议" width="150" />
          <el-table-column prop="audit_basis" label="审核依据" width="180" />
          <el-table-column prop="severity" label="严重程度" width="100">
            <template #default="scope">{{ severityLabel(scope.row.severity) }}</template>
          </el-table-column>
          <el-table-column prop="language" label="语言" width="100">
            <template #default="scope">{{ languageLabel(scope.row.language) }}</template>
          </el-table-column>
          <el-table-column prop="created_at" label="创建时间" width="180" sortable="custom">
            <template #default="scope">{{ formatDateTime(scope.row.created_at) }}</template>
          </el-table-column>
          <el-table-column label="操作" width="180">
            <template #default="scope">
              <el-button size="small" @click="editRule(scope.row)">编辑</el-button>
              <el-button size="small" type="danger" @click="deleteRule(scope.row.id)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>
      </div>

      <el-dialog v-model="showRuleDialog" :title="editingRule ? '编辑规则' : '添加规则'" width="550px">
        <el-form :model="ruleForm" label-width="80px">
          <el-form-item label="规则编号">
            <el-input v-model="ruleForm.rule_no" placeholder="如：R001" :disabled="!!editingRule" />
          </el-form-item>
          <el-form-item label="分类">
            <el-input v-model="ruleForm.category" placeholder="如：标点符号" />
          </el-form-item>
          <el-form-item label="规则描述">
            <el-input v-model="ruleForm.description" placeholder="规则描述" />
          </el-form-item>
          <el-form-item label="正则">
            <el-input v-model="ruleForm.regex" placeholder="正则表达式" />
          </el-form-item>
          <el-form-item label="示例">
            <el-input v-model="ruleForm.example" placeholder="示例文本" />
          </el-form-item>
          <el-form-item label="建议">
            <el-input v-model="ruleForm.suggestion" placeholder="修改建议" />
          </el-form-item>
          <el-form-item label="审核依据">
            <el-input v-model="ruleForm.audit_basis" placeholder="审核依据来源" />
          </el-form-item>
          <el-form-item label="严重程度">
            <el-select v-model="ruleForm.severity" placeholder="请选择严重程度">
              <el-option label="致命" value="fatal" />
              <el-option label="严重" value="serious" />
              <el-option label="一般" value="general" />
              <el-option label="建议" value="suggestion" />
            </el-select>
          </el-form-item>
          <el-form-item label="语言">
            <el-select v-model="ruleForm.language" placeholder="请选择语言">
              <el-option label="中英通用" value="both" />
              <el-option label="中文" value="cn" />
              <el-option label="英文" value="en" />
            </el-select>
          </el-form-item>
        </el-form>
        <template #footer>
          <el-button @click="showRuleDialog = false">取消</el-button>
          <el-button type="primary" @click="saveRule">保存</el-button>
        </template>
      </el-dialog>
    </div>

    <!-- 审核报告 -->
    <div v-if="currentView === 'reports'">
      <h2 class="page-title">审核报告</h2>
      <div class="table-section">
          <el-table :data="reviews" border>
          <el-table-column prop="id" label="任务ID" width="100" />
          <el-table-column prop="document_id" label="文档ID" width="100" />
          <el-table-column prop="document_name" label="文档名" />
          <el-table-column prop="status" label="状态" width="100">
            <template #default="scope">
              <el-tag :type="scope.row.status === 'completed' ? 'success' : scope.row.status === 'failed' ? 'danger' : scope.row.status === 'cancelled' ? 'warning' : 'info'">
                {{ scope.row.status === 'completed' ? '已完成' : scope.row.status === 'failed' ? '失败' : scope.row.status === 'cancelled' ? '已停止' : '进行中' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="total_issues" label="问题数" width="100" />
          <el-table-column prop="created_at" label="时间" width="180" />
          <el-table-column label="操作" width="140">
            <template #default="scope">
              <el-button size="small" @click="loadReport(scope.row.id)">查看报告</el-button>
            </template>
          </el-table-column>
        </el-table>
      </div>

      <div v-if="showReport" class="report-section">
        <h3>报告详情预览</h3>
        <div class="report-content">
          <div class="report-header">
            <div><strong>任务 ID：</strong>{{ currentReport.id }}</div>
            <div><strong>文档：</strong>{{ currentReport.document_name }}</div>
            <div><strong>模式：</strong>{{ currentReport.mode }}</div>
            <div><strong>状态：</strong>{{ currentReport.status === 'completed' ? '已完成' : currentReport.status === 'failed' ? '失败' : currentReport.status === 'cancelled' ? '已停止' : '进行中' }}</div>
            <div><strong>问题总数：</strong>{{ currentReport.total_issues }}</div>
            <div><strong>创建时间：</strong>{{ formatDateTime(currentReport.created_at) }}</div>
          </div>
          <div class="report-summary">
            <h4>概览</h4>
            <div class="stats-row">
              <span class="stat-item fatal">致命: {{ reportStats.fatal }}</span>
              <span class="stat-item serious">严重: {{ reportStats.serious }}</span>
              <span class="stat-item general">一般: {{ reportStats.general }}</span>
              <span class="stat-item suggestion">建议: {{ reportStats.suggestion }}</span>
            </div>
          </div>
          <div class="report-issues">
            <h4>问题列表（已确认 {{ visibleReportIssues.length }} / 待裁定 {{ holdReportIssues.length }}）</h4>
            <el-table :data="visibleReportIssues" border>
              <el-table-column prop="display_id" label="编号" width="90" />
              <el-table-column prop="severity" label="级别" width="100">
                <template #default="scope">
                  <el-tag :type="getSeverityType(scope.row.severity)">{{ getSeverityLabel(scope.row.severity) }}</el-tag>
                </template>
              </el-table-column>
              <el-table-column label="模型" width="110" v-if="showReportProviderColumn">
                <template #default="scope">
                  <div class="provider-tags">
                    <template v-if="scope.row.providers">
                      <el-tag
                        v-for="p in parseProviders(scope.row.providers)"
                        :key="p"
                        size="small"
                        :type="providerTagType(p)"
                        effect="plain"
                        class="provider-tag-item"
                      >
                        {{ providerDisplayName(p) }}
                      </el-tag>
                      <el-tooltip v-if="parseProviders(scope.row.providers).length > 1"
                        content="多模型交叉验证，置信度更高" placement="top">
                        <el-tag size="small" type="success" effect="dark" class="provider-tag-item">
                          ✓{{ parseProviders(scope.row.providers).length }}
                        </el-tag>
                      </el-tooltip>
                    </template>
                    <span v-else style="color:#999;font-size:11px">-</span>
                  </div>
                </template>
              </el-table-column>
              <el-table-column prop="category" label="分类" width="120" />
              <el-table-column label="章节" width="180">
                <template #default="scope">
                  {{ issueChapterLabel(scope.row) }}
                </template>
              </el-table-column>
              <el-table-column label="上下文" min-width="500">
                <template #default="scope">
                  <span class="context-text" v-html="renderIssueContext(scope.row, currentReport?.mode)"></span>
                </template>
              </el-table-column>
              <el-table-column prop="suggestion" label="建议" min-width="200" />
              <el-table-column prop="audit_basis" label="审核依据" min-width="200" />
            </el-table>
            <h4 v-if="holdReportIssues.length" style="margin-top:16px">待裁定疑点</h4>
            <el-table v-if="holdReportIssues.length" :data="holdReportIssues" border>
              <el-table-column prop="display_id" label="编号" width="90" />
              <el-table-column prop="severity" label="级别" width="100">
                <template #default="scope">
                  <el-tag :type="getSeverityType(scope.row.severity)">{{ getSeverityLabel(scope.row.severity) }}</el-tag>
                </template>
              </el-table-column>
              <el-table-column prop="category" label="分类" width="120" />
              <el-table-column label="章节" width="180">
                <template #default="scope">
                  {{ issueChapterLabel(scope.row) }}
                </template>
              </el-table-column>
              <el-table-column label="上下文" min-width="500">
                <template #default="scope">
                  <span class="context-text" v-html="renderIssueContext(scope.row, currentReport?.mode)"></span>
                </template>
              </el-table-column>
              <el-table-column prop="suggestion" label="建议" min-width="200" />
              <el-table-column prop="audit_basis" label="审核依据" min-width="200" />
            </el-table>
          </div>
        </div>
        <div class="report-actions">
          <el-button type="primary" @click="exportReport">导出报告</el-button>
        </div>
      </div>
    </div>

  </div>
</template>

<script setup>
import { ref, computed, onMounted, onUnmounted, onActivated, onDeactivated, watch, reactive } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { documentAPI, reviewAPI, rulesAPI, getAPIErrorMessage, getBlobErrorMessage } from '@/api'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Loading } from '@element-plus/icons-vue'
import PdfPreview from '@/components/PdfPreview.vue'

defineOptions({ name: 'Review' })

const route = useRoute()
const router = useRouter()
const documents = ref([])
const reviews = ref([])
const documentReviews = ref([])
const documentsLoading = ref(false)
const reviewsLoading = ref(false)
const issues = ref([])
const rules = ref([])
const showReport = ref(false)
const currentReport = ref(null)

// 行内报告：按任务ID存储问题列表和筛选条件
const taskIssues = reactive({})
const rowFilters = reactive({})

// 文档审核状态 (按文档ID存储)
const docReviewStatus = reactive({})
let reviewsPollingTimer = null
let snippetProgressTimer = null
let sseConnections = new Map()  // reviewId → EventSource

// 问题详情弹窗
const issueDialogVisible = ref(false)
const currentTaskId = ref(null)
const issuePdfPreviewVisible = ref(false)
const issuePdfPreviewRef = ref(null)
const issuePdfSourceUrl = ref('')
const issuePdfSourceName = ref('')
const issuePdfSourceLoading = ref(false)
const issuePdfSourceError = ref('')
const issuePdfHighlightPage = ref(0)
const issuePdfHighlightKey = ref('')
const issueViewTab = ref('visible')
const issueFilter = reactive({ keyword: '', category: '', status: '', severity: '', source: '' })
const selectedIssueIds = ref([])
const issueTableRef = ref(null)
const issuePage = ref(1)
const issuePageSize = ref(50)
const taskPage = ref(1)
const taskPageSize = ref(20)
const documentKeyword = ref('')
const taskFilter = reactive({ keyword: '', status: '' })
const manualIssueDialogVisible = ref(false)
const manualIssueSaving = ref(false)
const manualIssueForm = ref({ severity: 'general', category: '人工补充', chapter: '', original_text: '', suggestion: '', description: '' })
const parsedTextDialogVisible = ref(false)
const parsedTextLoading = ref(false)
const parsedTextMeta = ref(null)
const parsedTextContent = ref('')
const goldCompareDialogVisible = ref(false)
const goldCompareLoading = ref(false)
const goldCompareResult = ref(null)
const auditTraces = ref([])  // AI调用追踪数据
const coverageData = ref(null) // 审核覆盖率数据
const showCoverage = ref(false) // 是否展示覆盖率面板
const terminologyData = ref(null) // 术语匹配率分析数据
const showTerminology = ref(false) // 是否展示术语面板
const reviewObservations = ref([])
const hideSuspectedFalsePositives = ref(true)
const showAuditTraces = ref(false)  // 是否展开AI追踪面板
const dialogCategories = computed(() => {
  const set = new Set()
  const list = taskIssues[currentTaskId.value] || []
  for (const i of list) {
    if (i.category) set.add(i.category)
  }
  return Array.from(set).sort()
})
const dialogSources = computed(() => {
  const set = new Set()
  const list = taskIssues[currentTaskId.value] || []
  for (const item of list) {
    if (item.source) set.add(item.source)
  }
  return Array.from(set).sort()
})
const filteredDialogIssues = computed(() => {
  const list = taskIssues[currentTaskId.value] || []
  const holdView = issueViewTab.value === 'hold'
  return list.filter(i => {
    if (issueVisibility(i) !== (holdView ? 'hold' : 'visible')) return false
    if (issueFilter.category && i.category !== issueFilter.category) return false
    if (!holdView && issueFilter.status && (i.status || 'pending') !== issueFilter.status) return false
    if (issueFilter.severity && i.severity !== issueFilter.severity) return false
    if (issueFilter.source && String(i.source || '') !== issueFilter.source) return false
    if (issueFilter.keyword) {
      if (!issueSearchHaystack(i).includes(issueFilter.keyword.toLowerCase())) return false
    }
    if (!holdView && hideSuspectedFalsePositives.value && issueHasFlag(i, 'possible_false_positive')) return false
    return true
  })
})
const pagedDialogIssues = computed(() => {
  const start = (issuePage.value - 1) * issuePageSize.value
  return filteredDialogIssues.value.slice(start, start + issuePageSize.value)
})
const historyReviews = computed(() => {
  const keyword = String(taskFilter.keyword || '').trim().toLowerCase()
  return (reviews.value || []).filter(review => {
    if (taskFilter.status && review.status !== taskFilter.status) return false
    if (keyword) {
      const haystack = `${review.id || ''} ${review.document_name || ''} ${reviewModeLabel(review.mode)}`.toLowerCase()
      if (!haystack.includes(keyword)) return false
    }
    return true
  })
})
const suspectedFalsePositiveCount = computed(() => {
  const list = taskIssues[currentTaskId.value] || []
  return list.filter(item => issueVisibility(item) === 'visible' && issueHasFlag(item, 'possible_false_positive')).length
})
const holdIssueCount = computed(() => {
  const list = taskIssues[currentTaskId.value] || []
  return list.filter(item => issueVisibility(item) === 'hold').length
})
const visibleIssueCount = computed(() => {
  const list = taskIssues[currentTaskId.value] || []
  return list.filter(item => issueVisibility(item) === 'visible').length
})
const holdDialogGroups = computed(() => {
  const list = taskIssues[currentTaskId.value] || []
  const groups = new Map()
  for (const item of list) {
    if (issueVisibility(item) !== 'hold') continue
    const category = String(item.category || '未分类').trim() || '未分类'
    groups.set(category, (groups.get(category) || 0) + 1)
  }
  return Array.from(groups, ([category, count]) => ({ category, count }))
})
const pagedReviews = computed(() => {
  const start = (taskPage.value - 1) * taskPageSize.value
  return historyReviews.value.slice(start, start + taskPageSize.value)
})
const filteredDocuments = computed(() => {
  const keyword = String(documentKeyword.value || '').trim().toLowerCase()
  if (!keyword) return documents.value
  return documents.value.filter(doc => {
    const filename = String(doc.filename || '').toLowerCase()
    return filename.includes(keyword) || String(doc.id).includes(keyword)
  })
})
const topRuleHits = computed(() => {
  const hits = coverageData.value?.rule_hits || {}
  return Object.entries(hits)
    .sort((left, right) => Number(right[1]) - Number(left[1]))
    .slice(0, 10)
})
const terminologyDistItems = computed(() => {
  const d = terminologyData.value?.distribution
  if (!d) return []
  const total = d.total_occurrences || 1
  return [
    { key: 'golden', label: '102% 完美', value: d.golden_match || 0, color: '#00C853', pct: Math.round((d.golden_match || 0) / total * 100) },
    { key: 'context', label: '101% 上下文', value: d.context_match || 0, color: '#00E676', pct: Math.round((d.context_match || 0) / total * 100) },
    { key: 'perfect', label: '100% 完全', value: d.perfect_match || 0, color: '#67c23a', pct: Math.round((d.perfect_match || 0) / total * 100) },
    { key: 'high', label: '85-99%', value: d.high_match || 0, color: '#85CE61', pct: Math.round((d.high_match || 0) / total * 100) },
    { key: 'medium', label: '75-84%', value: d.medium_match || 0, color: '#E6A23C', pct: Math.round((d.medium_match || 0) / total * 100) },
    { key: 'low', label: '50-74%', value: d.low_match || 0, color: '#E6A23C', pct: Math.round((d.low_match || 0) / total * 100) },
    { key: 'vlow', label: '1-49%', value: d.very_low_match || 0, color: '#F56C6C', pct: Math.round((d.very_low_match || 0) / total * 100) },
    { key: 'new', label: '新句段', value: d.new_segment || 0, color: '#909399', pct: Math.round((d.new_segment || 0) / total * 100) },
  ]
})

const terminologyUnavailable = computed(() => {
  const data = terminologyData.value
  if (!data) return false
  if (data.error) return true
  const totalTerms = Number(data.summary?.total_terms_in_db ?? data.total_terms ?? 0)
  const totalOccurrences = Number(data.distribution?.total_occurrences ?? data.match_count ?? 0)
  return totalTerms <= 0 && totalOccurrences <= 0
})

const terminologyUnavailableMessage = computed(() => {
  const data = terminologyData.value || {}
  if (data.error) return data.error
  return '暂无可用术语库或术语分析结果，当前不计算术语匹配率'
})

const filteredDialogExcelRowCount = computed(() => {
  const rows = new Set()
  for (const issue of filteredDialogIssues.value) {
    const position = parseMaybeJson(issue.position)
    if (!position || !position.sheet || !position.row) continue
    rows.add(`${position.sheet}:${position.row}`)
  }
  return rows.size
})

// AI调用追踪计算属性
const totalTraceTokens = computed(() => {
  return auditTraces.value.reduce((sum, t) => sum + (t.total_tokens || 0), 0)
})
const totalTraceLatency = computed(() => {
  return auditTraces.value.reduce((sum, t) => sum + (t.latency_ms || 0), 0)
})
const traceProviders = computed(() => {
  return [...new Set(auditTraces.value.map(t => t.provider).filter(Boolean))]
})

function formatIssueDisplayId(index) {
  const offset = (issuePage.value - 1) * issuePageSize.value
  return String(offset + index + 1).padStart(3, '0')
}

function issueSuggestionFullText(issue) {
  const suggestion = String(issue?.suggestion || '').trim()
  const description = normalizeIssueDescription(issue)
  if (suggestion && description && description !== suggestion) {
    return `${suggestion}\n\n说明：${description}`
  }
  return suggestion || description || '-'
}

function normalizeIssueDescription(issue) {
  let text = String(issue?.description || '')
    .trim()
    .replace(/^问题说明[:：]\s*/, '')
    .replace(/^问题[:：]\s*/, '')
    .replace(/\s+/g, ' ')
  text = text
    .replace(/原文片段[:：]\s*['"“”‘’]?[^；;。]*(?:[；;。]|$)/g, '')
    .replace(/疑似错误(?:词|短语)[:：]\s*\[[^\]]+\][；;。]?/g, '')
    .replace(/建议(?:修改词|修改为|修改短语)?[:：]?\s*\[[^\]]+\][；;。]?/g, '')
    .replace(/是否确定[:：]\s*确定[；;。]?/g, '')
    .replace(/；\s*；/g, '；')
    .replace(/^[；;。\s]+|[；;。\s]+$/g, '')
    .trim()
  return text
}

function compactSuggestionText(text) {
  return String(text || '').replace(/\s+/g, ' ').trim()
}

function extractSuggestionReplacement(issue) {
  const suggestion = String(issue?.suggestion || '').trim()
  if (!suggestion) return ''
  const patterns = [
    /建议(?:改为|替换为|统一为|写为)\s*[:：]?\s*(.+?)(?=[。；;]|$)/i,
    /(?:->|→)\s*(.+)$/,
  ]
  for (const pattern of patterns) {
    const match = suggestion.match(pattern)
    if (!match) continue
    const candidate = String(match[1] || '').trim().replace(/[。；;]+$/, '')
    if (candidate && !/[，,。；;].{8,}/.test(candidate)) return candidate
  }
  // 兜底：仅当整条建议本身就是一个「裸词」时才作为替换文本。
  // 禁止把「拼写错误：xxx 应为 yyy」这类描述性整句当作替换内容，
  // 否则会与原文做字符级 diff 产出误导性的错误建议。
  const bare = suggestion.replace(/[。；;！？]+$/, '')
  const looksLikeBareTerm = bare.length <= 40
    && !/[\s，,。；;：:、（）()「」“”]/.test(bare)
    && !/^(?:请|需|应|确认|建议|核对|检查|删除|补充|补齐|控制|将|使用|保留)/.test(bare)
  return looksLikeBareTerm ? bare : ''
}

function describeSuggestionChange(original, replacement) {
  const before = String(original || '').trim()
  const after = String(replacement || '').trim()
  if (!before || !after || before === after) return ''
  if (isNumericUnitSpacingChange(before, after)) {
    return '在数字与单位之间补充空格'
  }

  let prefix = 0
  const maxPrefix = Math.min(before.length, after.length)
  while (prefix < maxPrefix && before[prefix] === after[prefix]) prefix += 1

  let suffix = 0
  const maxSuffix = Math.min(before.length - prefix, after.length - prefix)
  while (
    suffix < maxSuffix
    && before[before.length - 1 - suffix] === after[after.length - 1 - suffix]
  ) {
    suffix += 1
  }

  const removed = before.slice(prefix, before.length - suffix).trim()
  const added = after.slice(prefix, after.length - suffix).trim()
  if (removed && added) {
    if (removed.length > 120 || added.length > 120) {
      return `建议改为“${after}”`
    }
    return `将“${removed}”改为“${added}”`
  }
  if (!removed && added) {
    return `补充“${added}”`
  }
  if (removed && !added) {
    return `删除“${removed}”`
  }
  return `建议改为“${after}”`
}

function isNumericUnitSpacingChange(before, after) {
  const compactBefore = before.replace(/\s+/g, '')
  const compactAfter = after.replace(/\s+/g, '')
  if (compactBefore !== compactAfter) return false
  return /\d\s+(?:VDC|VAC|A|mA|VA|Hz|kHz|MHz|mL|μL|uL|℃|°C|kg|g|mg|mm|cm|m)\b/i.test(after)
}

function issueSuggestionOverview(issue) {
  const replacement = extractSuggestionReplacement(issue)
  const original = String(issue?.original_text || '').trim()
  if (replacement && original && replacement !== original) {
    const change = describeSuggestionChange(original, replacement)
    if (change) return change
  }

  // 无法给出精确替换时直接展示建议原文，避免无信息量的占位文案导致建议内容丢失
  const suggestion = compactSuggestionText(issue?.suggestion)
  if (suggestion) return suggestion
  // 单行展示：没有建议时回落到说明，避免「建议」列整格空白
  const description = normalizeIssueDescription(issue)
  if (description) return description
  return ''
}

function issueSuggestionDetail(issue) {
  const full = compactSuggestionText(issue?.suggestion)
  if (!full) return ''
  const overview = issueSuggestionOverview(issue)
  if (!overview || full === overview) return ''
  if (overview.includes(full) && full.length >= 8) return ''
  return full
}

// 搜索范围与「原文」「建议」两列实际渲染的内容保持一致：
// 原文列展示扩展后的 context，建议列展示完整建议与规则号，避免搜到却看不见。
function issueSearchHaystack(issue) {
  const original = normalizeDisplayText(issue?.original_text)
  const context = normalizeDisplayText(issue?.context)
  const shownOriginal = context && context.length > original.length ? context : original
  const suggestion = compactSuggestionText(issue?.suggestion)
  const description = normalizeIssueDescription(issue)
  const chapter = String(issue?.chapter || '')
  const category = String(issue?.category || '')
  const rule = String(issue?.rule || '')
  const source = sourceLabel(issue?.source)
  const page = issuePageLabel(issue)
  return `${shownOriginal} ${suggestion} ${description} ${chapter} ${page} ${category} ${rule} ${source}`.toLowerCase()
}

function percentText(value) {
  const number = Number(value)
  if (!Number.isFinite(number)) return '0%'
  return `${(number * 100).toFixed(1)}%`
}

function resetManualIssueForm() {
  manualIssueForm.value = { severity: 'general', category: '人工补充', chapter: '', original_text: '', suggestion: '', description: '' }
}

function openManualIssueDialog() {
  if (!currentTaskId.value) {
    ElMessage.warning('请先打开审核任务')
    return
  }
  resetManualIssueForm()
  manualIssueDialogVisible.value = true
}

async function openManualIssueDialogForTask(row) {
  if (!row?.id) return
  currentTaskId.value = row.id
  currentReport.value = row
  // Load the full issue list first so the new entry is not the only one counted.
  await loadReviewIssues(row.id)
  openManualIssueDialog()
}

async function saveManualIssue() {
  if (!currentTaskId.value) {
    ElMessage.warning('请先打开审核任务')
    return
  }
  if (!manualIssueForm.value.original_text.trim()) {
    ElMessage.warning('请填写问题原文')
    return
  }
  manualIssueSaving.value = true
  try {
    const response = await reviewAPI.createManualIssue(currentTaskId.value, manualIssueForm.value)
    const created = response.data
    taskIssues[currentTaskId.value] = [created, ...(taskIssues[currentTaskId.value] || [])]
    issues.value = [created, ...issues.value]
    manualIssueDialogVisible.value = false
    ElMessage.success('已补充上报漏检问题')
  } catch (error) {
    ElMessage.error(`补充上报失败: ${getAPIErrorMessage(error)}`)
  } finally {
    manualIssueSaving.value = false
  }
}

// 判定状态统计 (按任务ID)
const judgmentStats = computed(() => {
  const stats = {}
  for (const review of reviews.value || []) {
    if (review?.id != null) {
      stats[review.id] = review.judgment_stats || emptyJudgmentStats()
    }
  }
  for (const key in taskIssues) {
    if (Array.isArray(taskIssues[key])) {
      stats[key] = computeJudgmentStats(taskIssues[key])
    }
  }
  return stats
})

const showRuleDialog = ref(false)

// 多模型交叉验证：是否显示"模型"列
const showProviderColumn = computed(() => {
  return issues.value.some(issue => {
    try {
      const providers = typeof issue.providers === 'string'
        ? JSON.parse(issue.providers) : issue.providers
      return Array.isArray(providers) && providers.length > 0
    } catch { return false }
  })
})

const showReportProviderColumn = computed(() => {
  return visibleReportIssues.value.some(issue => {
    try {
      const providers = typeof issue.providers === 'string'
        ? JSON.parse(issue.providers) : issue.providers
      return Array.isArray(providers) && providers.length > 0
    } catch { return false }
  })
})

function parseProviders(providers) {
  if (!providers) return []
  if (Array.isArray(providers)) return providers
  try {
    const parsed = JSON.parse(providers)
    return Array.isArray(parsed) ? parsed : [providers]
  } catch { return [providers] }
}

function providerDisplayName(provider) {
  const names = { qwen: 'Qwen', deepseek: 'DeepSeek', kimi: 'Kimi', arkclaw: 'ArkClaw', mcai: 'MCAI', proxy: 'Proxy' }
  return names[provider] || provider.toUpperCase()
}
const editingRule = ref(null)
const ruleForm = ref({ rule_no: '', category: '', description: '', regex: '', example: '', suggestion: '', audit_basis: '', severity: 'general', language: 'both' })
const transferRuleDialogVisible = ref(false)
const transferRuleSourceIssue = ref(null)
const transferRuleForm = ref({ rule_no: '', category: '', description: '', regex: '', example: '', suggestion: '', audit_basis: '', language: 'both' })

const selectedRules = ref([])

const uploadUrl = '/api/documents/upload/'
const reviewMode = ref('hybrid')
const selectedProvider = ref('')
const availableModels = ref([])
const providerLoading = ref(true)

const selectedProviderLabel = computed(() => {
  if (!selectedProvider.value) return '默认'
  const model = availableModels.value.find(m => m.name === selectedProvider.value)
  return model ? model.label : selectedProvider.value
})
const reviewSubTab = ref('single')
const snippetText = ref('')
const snippetSubmitting = ref(false)
const snippetDocumentId = ref(null)
const snippetReviewState = ref(null)
const snippetStatus = computed(() => snippetReviewState.value)
const snippetPreviewIssues = ref([])
const snippetPreviewReviewId = ref(null)
const snippetPreviewError = ref(false)
const visibleSnippetPreviewIssues = computed(() => snippetPreviewIssues.value.slice(0, 8))
const canStartSnippetReview = computed(() => {
  if (!String(snippetText.value || '').trim()) return false
  if (snippetSubmitting.value) return false
  if (snippetStatus.value?.status === 'running') return false
  if (reviewMode.value === 'hybrid' && (providerLoading.value || availableModels.value.length === 0 || !selectedProvider.value)) return false
  return true
})
const canClearSnippet = computed(() => {
  if (snippetStatus.value?.status === 'running' || snippetSubmitting.value) return false
  return Boolean(String(snippetText.value || '').trim() || snippetReviewState.value)
})
const compareMode = ref('both')
const compareView = ref('table')
const compareSubmitting = ref(false)
const compareResult = ref(null)
const showCompareConsistent = ref(false)
const compareMainFile = ref(null)
const compareMainFileList = ref([])
const compareReferenceFiles = ref([])
const compareReferenceFileList = ref([])
const compareMainUploadRef = ref(null)

const visibleCompareRows = computed(() => {
  const rows = compareResult.value?.compare_rows || []
  if (showCompareConsistent.value) return rows
  return rows.filter((row) => row.level !== '一致')
})

const visibleParamCompareRows = computed(() => {
  return visibleCompareRows.value.filter((row) => row.kind !== 'bilingual')
})

const visibleBilingualCompareRows = computed(() => {
  const rows = (compareResult.value?.compare_rows || []).filter((row) => row.kind === 'bilingual')
  if (showCompareConsistent.value) return rows
  const diffs = rows.filter((row) => row.level !== '一致')
  return diffs.length ? diffs : rows
})

const compareReferenceColumns = computed(() => {
  const documents = compareResult.value?.reference_documents || []
  if (documents.length) return documents
  const firstRow = compareResult.value?.compare_rows?.[0]
  return firstRow?.reference_values || []
})

// 中英句对对照：默认只显示差异句；开关打开后显示全部句对
const visibleSegmentPairs = computed(() => {
  const pairs = compareResult.value?.segment_pairs || []
  if (showCompareConsistent.value) return pairs
  return pairs.filter((pair) => pair.status === 'diff')
})

watch(reviewSubTab, (tab) => {
  if (tab === 'single') {
    compareResult.value = null
    showCompareConsistent.value = false
  }
})

watch(
  () => [issueFilter.keyword, issueFilter.category, issueFilter.status, issueFilter.severity, issueFilter.source],
  () => {
    issuePage.value = 1
  }
)

watch(filteredDialogIssues, (list) => {
  const maxPage = Math.max(1, Math.ceil(list.length / issuePageSize.value) || 1)
  if (issuePage.value > maxPage) {
    issuePage.value = maxPage
  }
})

watch(issueViewTab, () => {
  issuePage.value = 1
})

watch(historyReviews, (list) => {
  const maxPage = Math.max(1, Math.ceil(list.length / taskPageSize.value) || 1)
  if (taskPage.value > maxPage) {
    taskPage.value = maxPage
  }
})

watch(
  () => [taskFilter.keyword, taskFilter.status],
  () => {
    taskPage.value = 1
  }
)

function goReviewTasks() {
  router.push('/review/tasks')
}
const uploadProgress = ref(0)
const uploadProgressText = ref('')
let uploadingTempId = 0

const sortField = ref('rule_no')
const sortOrder = ref('asc')

const currentView = computed(() => {
  if (route.path === '/review/tasks') return 'tasks'
  if (route.path === '/review/rules') return 'rules'
  return 'documents'
})

const reportStats = computed(() => {
  const stats = { fatal: 0, serious: 0, general: 0, suggestion: 0 }
  issues.value.forEach(issue => {
    if (issueVisibility(issue) !== 'visible') return
    if (stats[issue.severity] !== undefined) stats[issue.severity]++
  })
  return stats
})

const reportIssues = computed(() => {
  return issues.value
    .filter(issue => ['visible', 'hold'].includes(issueVisibility(issue)))
    .map((issue, index) => ({
      ...issue,
      display_id: `#${String(index + 1).padStart(4, '0')}`,
      db_id: issue.id,
    }))
})

const visibleReportIssues = computed(() => {
  return reportIssues.value
    .filter(issue => issueVisibility(issue) === 'visible')
})

const holdReportIssues = computed(() => {
  return reportIssues.value
    .filter(issue => issueVisibility(issue) === 'hold')
    .sort((left, right) => String(left.category || '未分类').localeCompare(String(right.category || '未分类')))
})

watch(() => route.path, () => {
  loadByView()
})

onMounted(() => {
  loadByView()
  loadProviders()
})

onActivated(() => {
  loadByView()
})

onDeactivated(() => {
  stopReviewsPolling()
  stopSnippetProgressPolling()
})

function loadByView() {
  stopReviewsPolling()
  if (currentView.value === 'documents') loadDocuments()
  else if (currentView.value === 'tasks' || currentView.value === 'reports') loadReviews()
  else if (currentView.value === 'rules') loadRules()
}

async function loadProviders() {
  providerLoading.value = true
  try {
    const resp = await reviewAPI.getProviderStatus()
    const data = resp.data
    availableModels.value = (data.models || []).filter(m => m.available)
    // 设置默认 provider（单选默认）
    if (availableModels.value.length > 0) {
      const defaultName = data.default_provider
      const defaultMatch = availableModels.value.find(m => m.name === defaultName)
      if (defaultMatch) {
        selectedProvider.value = defaultMatch.name
      } else {
        selectedProvider.value = availableModels.value[0].name
      }
    } else {
      selectedProvider.value = ''
    }
  } catch (e) {
    console.error('Failed to load AI providers:', e)
    availableModels.value = []
    selectedProvider.value = ''
  } finally {
    providerLoading.value = false
  }
}

async function loadDocuments() {
  documentsLoading.value = true
  try {
    const [docResp, reviewResp] = await Promise.all([
      documentAPI.list(),
      reviewAPI.list({ latest_only: true, limit: 500 })
    ])
    const uploadingDocs = documents.value.filter(doc => String(doc.id).startsWith('uploading-'))
    const listedDocs = (docResp.data || []).filter(doc => !isSnippetDocument(doc))
    documents.value = [...uploadingDocs, ...listedDocs]
    documentReviews.value = reviewResp.data || []
    syncDocumentStatusesFromReviews(documentReviews.value)
    syncSnippetReviewState(documentReviews.value)
    syncReviewsPolling()
  } catch (e) {
    ElMessage.error(`加载文档列表失败: ${getAPIErrorMessage(e)}`)
  } finally {
    documentsLoading.value = false
  }
}

async function loadReviews() {
  reviewsLoading.value = true
  try {
    const resp = await reviewAPI.list({ limit: 500 })
    reviews.value = resp.data || []
    if (currentView.value === 'documents') {
      syncDocumentStatusesFromReviews(reviews.value)
    }
    syncSnippetReviewState(reviews.value)
    syncReviewsPolling()
  } catch (e) {
    ElMessage.error(`加载任务列表失败: ${getAPIErrorMessage(e)}`)
  } finally {
    reviewsLoading.value = false
  }
}

function syncDocumentStatusesFromReviews(reviewList) {
  const reviewMap = {}
  for (const review of reviewList || []) {
    if (!reviewMap[review.document_id] || review.id > reviewMap[review.document_id].id) {
      reviewMap[review.document_id] = review
    }
  }

  const activeDocIds = new Set()
  for (const doc of documents.value) {
    const latestReview = reviewMap[doc.id]
    const docCreatedAt = new Date(doc.created_at || 0).getTime()
    const reviewCreatedAt = new Date(latestReview?.created_at || 0).getTime()
    const hasValidReview = Boolean(latestReview) && (!docCreatedAt || !reviewCreatedAt || reviewCreatedAt >= docCreatedAt)

    if (!hasValidReview) {
      delete docReviewStatus[doc.id]
      continue
    }

    const progressInfo = latestReview.progress || null
    const progressValue = latestReview.status === 'completed'
      ? 100
      : latestReview.status === 'running'
        ? (progressInfo?.progress || 0)
        : 0
    const message = latestReview.status === 'completed'
      ? reviewCompletionText(latestReview)
      : latestReview.status === 'failed'
        ? reviewFailureText(latestReview)
        : latestReview.status === 'cancelled'
          ? '审核已停止'
          : reviewProgressText(progressInfo)

    docReviewStatus[doc.id] = {
      review_id: latestReview.id,
      status: latestReview.status,
      progress: progressValue,
      message,
      summary: latestReview.summary,
      total_issues: latestReview.total_issues
    }
    activeDocIds.add(String(doc.id))
  }

  Object.keys(docReviewStatus).forEach((docId) => {
    if (!activeDocIds.has(String(docId)) && !String(docId).startsWith('uploading-')) {
      delete docReviewStatus[docId]
    }
  })
}

function applySnippetReviewSnapshot(review, progress = null) {
  if (!review) return
  const progressInfo = progress || review.progress || null
  const status = progressInfo?.status || review.status
  const progressValue = status === 'completed' ? 100 : (progressInfo?.progress || 0)
  const message = status === 'completed'
    ? reviewCompletionText({ ...review, message: progressInfo?.message || review.message })
    : status === 'failed'
      ? reviewFailureText(review)
      : status === 'cancelled'
        ? '审核已停止'
        : (progressInfo?.message || progressInfo?.step || reviewProgressText(progressInfo))
  snippetDocumentId.value = review.document_id || snippetDocumentId.value
  snippetReviewState.value = {
    review_id: review.id,
    document_id: snippetDocumentId.value,
    status,
    progress: progressValue,
    message,
    summary: review.summary ?? snippetReviewState.value?.summary,
    total_issues: review.total_issues,
    mode: review.mode || snippetReviewState.value?.mode
  }
  if (status === 'completed' && review.id) {
    loadSnippetPreviewIssues(review.id)
  }
}

async function loadSnippetPreviewIssues(reviewId, force = false) {
  if (!reviewId) {
    snippetPreviewIssues.value = []
    snippetPreviewReviewId.value = null
    snippetPreviewError.value = false
    return
  }
  if (!force && snippetPreviewReviewId.value === reviewId && !snippetPreviewError.value) return
  snippetPreviewReviewId.value = reviewId
  snippetPreviewError.value = false
  try {
    const response = await reviewAPI.getIssues(reviewId)
    snippetPreviewIssues.value = response.data || []
    snippetPreviewError.value = false
  } catch (_) {
    snippetPreviewIssues.value = []
    snippetPreviewError.value = true
  }
}

function retrySnippetPreviewIssues() {
  const reviewId = snippetReviewState.value?.review_id
  if (!reviewId) return
  loadSnippetPreviewIssues(reviewId, true)
}

function syncSnippetReviewState(reviewList) {
  const reviewId = snippetReviewState.value?.review_id
  const documentId = snippetDocumentId.value
  if (!reviewId && !documentId) return
  const latest = (reviewList || []).find(review => reviewId && review.id === reviewId)
    || (reviewList || []).find(review => documentId && review.document_id === documentId)
  if (latest) applySnippetReviewSnapshot(latest)
}

function stopSnippetProgressPolling() {
  if (!snippetProgressTimer) return
  clearInterval(snippetProgressTimer)
  snippetProgressTimer = null
}

function startSnippetProgressPolling(reviewId) {
  stopSnippetProgressPolling()
  if (!reviewId) return
  const startedAt = Date.now()
  const MAX_FAILURES = 5
  const MAX_DURATION_MS = 10 * 60 * 1000
  let consecutiveFailures = 0
  const tick = async () => {
    try {
      const resp = await reviewAPI.getProgress(reviewId)
      const progress = resp.data || {}
      consecutiveFailures = 0
      // status 缺失时按 running 处理，避免陷入 undefined 状态的无效轮询
      const status = progress.status || 'running'
      applySnippetReviewSnapshot({
        id: reviewId,
        document_id: snippetDocumentId.value,
        status,
        total_issues: progress.total_issues
      }, progress)
      if (['completed', 'failed', 'cancelled', 'error', 'timeout'].includes(status)) {
        stopSnippetProgressPolling()
        if (status === 'completed') {
          try {
            const detail = await reviewAPI.get(reviewId)
            applySnippetReviewSnapshot(detail.data, { status: 'completed', progress: 100 })
          } catch (_) {}
        }
        return
      }
    } catch (_) {
      consecutiveFailures += 1
      if (consecutiveFailures >= MAX_FAILURES) {
        stopSnippetProgressPolling()
        snippetReviewState.value = {
          ...(snippetReviewState.value || {}),
          review_id: reviewId,
          status: 'failed',
          message: '进度查询连续失败，请稍后重试'
        }
        ElMessage.error('审核进度查询失败，请稍后重试')
        return
      }
    }
    if (Date.now() - startedAt > MAX_DURATION_MS) {
      stopSnippetProgressPolling()
      snippetReviewState.value = {
        ...(snippetReviewState.value || {}),
        review_id: reviewId,
        status: 'timeout',
        message: '审核超时，请到历史任务查看结果'
      }
      ElMessage.warning('审核超时，请到历史任务查看结果')
    }
  }
  tick()
  snippetProgressTimer = setInterval(tick, 1500)
}

function _getSSEBaseURL() {
  // 从 Vite 代理或直接 API 推导
  return import.meta.env.VITE_API_BASE || '/api'
}

function _connectSSEForReview(reviewId) {
  if (sseConnections.has(reviewId)) return  // 已连接

  const baseURL = _getSSEBaseURL()
  const url = `${baseURL}/review/${reviewId}/progress-stream`

  try {
    const es = new EventSource(url)
    sseConnections.set(reviewId, es)

    es.onmessage = (event) => {
      try {
        const progress = JSON.parse(event.data)
        const status = progress.status

        // 同步当前页面和文档页中的审核任务快照
        let matchedReview = null
        for (const reviewList of [reviews.value, documentReviews.value]) {
          const review = (reviewList || []).find(r => r.id === reviewId)
          if (review) {
            matchedReview = review
            review.progress = progress
            review.status = status
            if (status === 'completed') {
              review.total_issues = progress.total_issues || review.total_issues
            }
          }
        }

        // 同步到文档状态
        if (currentView.value === 'documents') {
          Object.keys(docReviewStatus).forEach((docId) => {
            const ds = docReviewStatus[docId]
            if (!ds || ds.review_id !== reviewId) return
            ds.status = status
            ds.progress = progress?.progress || 0
            ds.message = status === 'completed'
              ? reviewCompletionText(matchedReview)
              : status === 'failed'
                ? reviewFailureText(matchedReview)
                : status === 'cancelled'
                  ? '审核已停止'
                  : (progress?.message || progress?.step || '审核中...')
            if (progress?.summary) ds.summary = progress.summary
          })
        }

        if (snippetReviewState.value?.review_id === reviewId) {
          applySnippetReviewSnapshot(matchedReview || {
            id: reviewId,
            document_id: snippetDocumentId.value,
            status,
            total_issues: progress?.total_issues
          }, progress)
        }

        // 审核完成/失败时断开 SSE
        if (status === 'completed' || status === 'failed' || status === 'error' || status === 'timeout' || status === 'cancelled') {
          es.close()
          sseConnections.delete(reviewId)

          // 完成后重新加载以获取完整结果
          if (status === 'completed') {
            setTimeout(() => {
              if (currentView.value === 'documents') loadDocuments()
              else loadReviews()
            }, 500)
          } else if (status === 'cancelled') {
            setTimeout(() => {
              if (currentView.value === 'documents') loadDocuments()
              else loadReviews()
            }, 300)
          }
        }
      } catch (_) { /* 忽略解析错误 */ }
    }

    es.onerror = () => {
      // SSE 连接失败，关闭并回退到轮询
      es.close()
      sseConnections.delete(reviewId)
    }
  } catch (_) {
    // EventSource 不可用（如旧浏览器），回退到轮询
  }
}

function _disconnectAllSSE() {
  for (const [reviewId, es] of sseConnections) {
    es.close()
  }
  sseConnections.clear()
}

function _hasRunningReviews() {
  const activeReviews = currentView.value === 'documents' ? documentReviews.value : reviews.value
  if (snippetReviewState.value?.status === 'running') return true
  return (activeReviews || []).some(review => review.status === 'running')
}

function syncReviewsPolling() {
  stopReviewsPolling()
  if (currentView.value !== 'documents' && currentView.value !== 'tasks' && currentView.value !== 'reports') return
  if (!_hasRunningReviews()) return

  // 优先使用 SSE 实时推送
  const activeReviews = currentView.value === 'documents' ? documentReviews.value : reviews.value
  const runningReviews = (activeReviews || []).filter(r => r.status === 'running')
  if (
    snippetReviewState.value?.status === 'running'
    && snippetReviewState.value.review_id
    && !runningReviews.some(review => review.id === snippetReviewState.value.review_id)
  ) {
    runningReviews.push({ id: snippetReviewState.value.review_id, status: 'running' })
  }
  const supportsSSE = typeof EventSource !== 'undefined'

  if (supportsSSE) {
    for (const review of runningReviews) {
      _connectSSEForReview(review.id)
    }
  }

  // 轮询作为降级方案（每 10 秒一次，用于 SSE 不支持或连接断开时）
  reviewsPollingTimer = setInterval(async () => {
    // 检查是否有 SSE 活跃连接覆盖所有运行中的审核
    const allSSECovered = runningReviews.every(r => sseConnections.has(r.id))
    if (allSSECovered) {
      // SSE 覆盖良好，跳过本次轮询
      if (!_hasRunningReviews()) stopReviewsPolling()
      return
    }

    try {
      if (currentView.value === 'documents') {
        const resp = await reviewAPI.list({ latest_only: true, limit: 500 })
        documentReviews.value = resp.data || []
        syncDocumentStatusesFromReviews(documentReviews.value)
        syncSnippetReviewState(documentReviews.value)
      } else {
        const runningIds = new Set((reviews.value || []).filter(review => review.status === 'running').map(review => review.id))
        const resp = await reviewAPI.list({ status: 'running', limit: 500 })
        const runningReviewsResp = resp.data || []
        const returnedIds = new Set(runningReviewsResp.map(review => review.id))
        const finishedDuringPolling = [...runningIds].some(reviewId => !returnedIds.has(reviewId))

        if (finishedDuringPolling) {
          await loadReviews()
          return
        }

        const reviewMap = new Map((reviews.value || []).map(review => [review.id, review]))
        for (const review of runningReviewsResp) {
          reviewMap.set(review.id, review)
        }
        reviews.value = [...reviewMap.values()].sort((left, right) => (right.id || 0) - (left.id || 0))
      }
      if (!_hasRunningReviews()) {
        stopReviewsPolling()
      }
    } catch (error) {
      stopReviewsPolling()
    }
  }, 10000)  // SSE 降级轮询频率降低到 10 秒
}

function stopReviewsPolling() {
  _disconnectAllSSE()
  if (reviewsPollingTimer) {
    clearInterval(reviewsPollingTimer)
    reviewsPollingTimer = null
  }
}

async function loadRules() {
  try {
    const resp = await rulesAPI.list()
    rules.value = resp.data || []
  } catch (e) {
    ElMessage.error(`加载规则列表失败: ${getAPIErrorMessage(e)}`)
  }
}

function formatSize(size) {
  if (!size) return '-'
  if (size < 1024) return size + ' B'
  if (size < 1024 * 1024) return (size / 1024).toFixed(1) + ' KB'
  return (size / 1024 / 1024).toFixed(1) + ' MB'
}

function formatDateTime(dateStr) {
  if (!dateStr) return '-'
  const raw = String(dateStr).trim()
  const normalized = /[zZ]|[+-]\d{2}:?\d{2}$/.test(raw)
    ? raw
    : `${raw}Z`
  const date = new Date(normalized)
  if (Number.isNaN(date.getTime())) return raw.replace('T', ' ').slice(0, 19)
  // 与翻译历史、润色历史、知识库保持一致，统一输出 YYYY/MM/DD HH:mm:ss（北京时间）
  const parts = new Intl.DateTimeFormat('zh-CN', {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hourCycle: 'h23',
    timeZone: 'Asia/Shanghai',
  }).formatToParts(date).reduce((acc, part) => {
    acc[part.type] = part.value
    return acc
  }, {})
  return `${parts.year}/${parts.month}/${parts.day} ${parts.hour}:${parts.minute}:${parts.second}`
}

function beforeUpload(file) {
  const allowed = ['pdf', 'docx', 'xlsx', 'xls', 'md', 'zip', 'txt', 'idml']
  const ext = file.name.split('.').pop().toLowerCase()
  if (!allowed.includes(ext)) {
    ElMessage.error('不支持的文件格式: .' + ext)
    return false
  }
  if (file.size > 50 * 1024 * 1024) {
    ElMessage.error('文件大小超过 50MB')
    return false
  }
  return true
}

function validateCompareUpload(file) {
  return Boolean(file && beforeUpload(file))
}

function handleCompareMainChange(uploadFile) {
  const rawFile = uploadFile.raw || uploadFile
  if (!validateCompareUpload(rawFile)) {
    compareMainFile.value = null
    compareMainFileList.value = []
    return
  }
  compareMainFile.value = rawFile
  compareMainFileList.value = [uploadFile]
  clearCompareResult()
}

function clearCompareMainFile() {
  compareMainFile.value = null
  compareMainFileList.value = []
  clearCompareResult()
}

function clearCompareReferenceFiles() {
  compareReferenceFiles.value = []
  compareReferenceFileList.value = []
  clearCompareResult()
}

function handleCompareMainExceed(files) {
  const rawFile = Array.isArray(files) ? files[0] : files
  if (!validateCompareUpload(rawFile)) return
  const upload = compareMainUploadRef.value
  if (!upload) return
  // 主文档只保留 1 份：再次选择时替换已选文件，而不是静默忽略
  upload.clearFiles()
  upload.handleStart(rawFile)
}

function clearCompareResult() {
  compareResult.value = null
  showCompareConsistent.value = false
}

function resetCompareAudit() {
  compareMainFile.value = null
  compareMainFileList.value = []
  compareReferenceFiles.value = []
  compareReferenceFileList.value = []
  compareMainUploadRef.value?.clearFiles()
  clearCompareResult()
}

function handleCompareReferenceChange(_uploadFile, uploadFiles) {
  const validFiles = []
  const validUploadFiles = []
  for (const item of uploadFiles) {
    const rawFile = item.raw || item
    if (!validateCompareUpload(rawFile)) {
      continue
    }
    validFiles.push(rawFile)
    validUploadFiles.push(item)
  }
  compareReferenceFiles.value = validFiles
  compareReferenceFileList.value = validUploadFiles
  clearCompareResult()
}

function handleCompareReferenceRemove(_uploadFile, uploadFiles) {
  compareReferenceFiles.value = uploadFiles.map((item) => item.raw || item).filter(Boolean)
  compareReferenceFileList.value = [...uploadFiles]
  clearCompareResult()
}

function formatCompareHits(hits = []) {
  if (!hits.length) return '-'
  return hits.map((hit) => `第${hit.line_no}行: ${hit.context}`).join(' | ')
}

async function startCompareAudit() {
  if (!compareMainFile.value) {
    ElMessage.warning('请先上传主文档')
    return
  }
  if (!compareReferenceFiles.value.length) {
    ElMessage.warning('未提供参考文件，无法进行对比')
    return
  }

  compareSubmitting.value = true
  try {
    const response = await reviewAPI.compareAudit(compareMainFile.value, compareReferenceFiles.value, compareMode.value)
    showCompareConsistent.value = false
    compareView.value = 'table'
    compareResult.value = response.data
    await loadReviews()
    await loadDocuments()
    ElMessage.success(response.data?.summary?.bilingual ? '中英对照审核完成' : '对比审核完成')
  } catch (error) {
    compareResult.value = null
    ElMessage.error(`对比审核失败: ${getAPIErrorMessage(error)}`)
  } finally {
    compareSubmitting.value = false
  }
}

function insertUploadingPlaceholder(file) {
  const tempId = `uploading-${++uploadingTempId}`
  documents.value = [
    {
      id: tempId,
      filename: file.name,
      file_type: file.name.split('.').pop().toLowerCase(),
      file_size: file.size,
      status: 'uploading',
      created_at: new Date().toISOString()
    },
    ...documents.value.filter(doc => String(doc.id) !== tempId)
  ]
  return tempId
}

function removeUploadingPlaceholder(tempId) {
  documents.value = documents.value.filter(doc => String(doc.id) !== String(tempId))
}

function upsertDocumentRow(document) {
  if (!document?.id) return
  documents.value = [
    document,
    ...documents.value.filter(doc => String(doc.id) !== String(document.id) && !String(doc.id).startsWith('uploading-'))
  ]
}

function upsertReviewSnapshot(targetList, review) {
  if (!review?.id) return
  const next = [review, ...(targetList.value || []).filter(item => item.id !== review.id)]
  targetList.value = next.sort((left, right) => (right.id || 0) - (left.id || 0))
}

function saveBlobResponse(response, fallbackName) {
  const disposition = response.headers?.['content-disposition'] || ''
  const match = disposition.match(/filename\*?=(?:UTF-8'')?"?([^";]+)"?/i)
  const fileName = match ? decodeURIComponent(match[1]) : fallbackName
  const url = URL.createObjectURL(response.data)
  const link = document.createElement('a')
  link.href = url
  link.download = fileName
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  URL.revokeObjectURL(url)
}

async function downloadRulesTemplate() {
  try {
    const response = await rulesAPI.downloadTemplate()
    saveBlobResponse(response, 'rules_import_template.xlsx')
    ElMessage.success('模板已下载，按模板填写后导入')
  } catch (error) {
    ElMessage.error(`下载模板失败: ${await getBlobErrorMessage(error, '下载模板失败')}`)
  }
}

async function handleRulesFileChange(uploadFile) {
  const file = uploadFile?.raw
  if (!file) return
  if (!file.name.toLowerCase().endsWith('.xlsx')) {
    ElMessage.error('仅支持 .xlsx 格式的 Excel 文件')
    return
  }
  try {
    const response = await rulesAPI.importExcel(file)
    const created = Number(response.data?.created)
    const duplicates = Number(response.data?.duplicates) || 0
    const errors = Array.isArray(response.data?.errors) ? response.data.errors : []
    const imported = Number.isFinite(created) ? created : 0
    if (imported > 0) {
      ElMessage.success(`成功导入 ${imported} 条规则${duplicates > 0 ? `，跳过 ${duplicates} 条已存在的规则` : ''}`)
    } else if (!errors.length && duplicates > 0) {
      ElMessage.warning(`没有新增规则，${duplicates} 条规则编号已存在`)
    }
    if (errors.length) {
      const detail = errors.slice(0, 3).map(item => `第 ${item.row} 行：${item.message}`).join('；')
      ElMessage.warning(`${errors.length} 行未导入。${detail}${errors.length > 3 ? ' 等' : ''}`)
    }
    if (!imported && !errors.length && !duplicates) {
      ElMessage.warning('文件中没有可导入的规则')
    }
    loadRules()
  } catch (error) {
    ElMessage.error(`导入失败: ${getAPIErrorMessage(error)}`)
  }
}

async function uploadDocument(options) {
  const file = options.file
  const tempId = insertUploadingPlaceholder(file)
  uploadProgress.value = 1
  uploadProgressText.value = '上传中 1%'

  try {
    const response = await documentAPI.upload(file, {
      onUploadProgress: (event) => {
        if (!event.total) return
        const percent = Math.min(99, Math.max(1, Math.round((event.loaded / event.total) * 100)))
        uploadProgress.value = percent
        uploadProgressText.value = percent >= 99 ? '文件已上传，正在解析文档...' : `上传中 ${percent}%`
      }
    })
    uploadProgress.value = 100
    uploadProgressText.value = '文档已入库'
    removeUploadingPlaceholder(tempId)
    upsertDocumentRow(response.data)
    delete docReviewStatus[response.data.id]
    await loadDocuments()
    options.onSuccess?.(response.data)
    ElMessage.success('上传成功')
  } catch (error) {
    removeUploadingPlaceholder(tempId)
    options.onError?.(error)
    ElMessage.error(`上传失败: ${getAPIErrorMessage(error)}`)
  } finally {
    setTimeout(() => {
      uploadProgress.value = 0
      uploadProgressText.value = ''
    }, 600)
  }
}

function findPairedVisualDocumentId(documentId) {
  const current = documents.value.find(doc => String(doc.id) === String(documentId))
  if (!current) return null
  const fileType = String(current.file_type || current.fileType || '').toLowerCase()
  if (fileType !== 'docx') return null
  const stem = String(current.filename || current.name || '').replace(/\.[^.]+$/, '').toLowerCase()
  if (!stem) return null
  const paired = documents.value.find(doc => {
    const otherType = String(doc.file_type || doc.fileType || '').toLowerCase()
    const otherStem = String(doc.filename || doc.name || '').replace(/\.[^.]+$/, '').toLowerCase()
    return otherType === 'pdf' && otherStem === stem && String(doc.id) !== String(documentId)
  })
  return paired ? paired.id : null
}

async function startReview(documentId) {
  if (docReviewStatus[documentId]?.status === 'completed') {
    try {
      await ElMessageBox.confirm(
        '重新审核将新建一条审核任务并重新消耗模型调用，是否继续?',
        '重新审核',
        { confirmButtonText: '继续', cancelButtonText: '取消', type: 'warning' }
      )
    } catch { return }
  }
  if (isTemporaryDocumentId(documentId)) {
    ElMessage.warning('文档仍在上传处理中，请等待上传完成后再开始审核')
    return
  }
  try {
    const provider = reviewMode.value === 'hybrid' && selectedProvider.value
      ? selectedProvider.value
      : null
    const visualDocumentId = findPairedVisualDocumentId(documentId)
    const response = await reviewAPI.create(documentId, reviewMode.value, provider, {
      force: true,
      visual_document_id: visualDocumentId || undefined
    })
    const reviewId = response.data.review_id
    const taskStatus = response.data.status || 'running'
    const statusMessage = response.data.message || '审核任务已创建，正在初始化...'

    if (response.data.status === 'completed') {
      await loadReviewIssues(reviewId)
      await loadReviews()
      docReviewStatus[documentId] = {
        review_id: reviewId,
        status: 'completed',
        progress: 100,
        message: statusMessage,
        summary: JSON.stringify({ total: (taskIssues[reviewId] || []).length, cache_hit: true }),
        total_issues: (taskIssues[reviewId] || []).length
      }
      ElMessage.success(statusMessage)
      return
    }
    
    docReviewStatus[documentId] = {
      review_id: reviewId,
      status: taskStatus,
      progress: 0,
      message: statusMessage
    }
    upsertReviewSnapshot(documentReviews, {
      id: reviewId,
      document_id: documentId,
      status: taskStatus,
      mode: reviewMode.value,
      progress: { status: taskStatus, progress: 0, message: statusMessage },
      total_issues: 0,
      created_at: new Date().toISOString(),
    })
    syncReviewsPolling()
    await loadReviews()
  } catch (error) {
    docReviewStatus[documentId] = {
      status: 'failed',
      progress: 0,
      message: getAPIErrorMessage(error, '创建审核任务失败')
    }
    ElMessage.error(`审核失败，请重试: ${getAPIErrorMessage(error, '创建审核任务失败')}`)
  }
}

function isSnippetDocument(doc) {
  return String(doc?.file_type || '').toLowerCase() === 'txt' && String(doc?.filename || '').startsWith('文本片段_')
}

async function startSnippetReview() {
  const text = String(snippetText.value || '').trim()
  if (!text) {
    ElMessage.warning('请先粘贴要审核的句子或段落')
    return
  }
  if (reviewMode.value === 'hybrid' && (providerLoading.value || availableModels.value.length === 0 || !selectedProvider.value)) {
    ElMessage.warning('完整审核需要可用的 AI 模型')
    return
  }
  snippetSubmitting.value = true
  try {
    const provider = reviewMode.value === 'hybrid' && selectedProvider.value
      ? selectedProvider.value
      : null
    snippetReviewState.value = {
      review_id: null,
      status: 'running',
      progress: 0,
      message: '正在启动审核...'
    }
    snippetPreviewIssues.value = []
    snippetPreviewReviewId.value = null
    snippetPreviewError.value = false
    const response = await reviewAPI.createSnippet({
      text,
      mode: reviewMode.value,
      provider,
      force: true
    })
    const reviewId = response.data.review_id
    const documentId = response.data.document_id
    const statusMessage = response.data.message || '正在审核，请稍候'
    snippetDocumentId.value = documentId
    snippetReviewState.value = {
      review_id: reviewId,
      document_id: documentId,
      status: response.data.status || 'running',
      progress: 0,
      message: statusMessage,
      mode: `snippet:${reviewMode.value}`
    }
    upsertReviewSnapshot(documentReviews, {
      id: reviewId,
      document_id: documentId,
      status: response.data.status || 'running',
      mode: `snippet:${reviewMode.value}`,
      progress: { status: response.data.status || 'running', progress: 0, message: statusMessage },
      total_issues: 0,
      created_at: new Date().toISOString(),
    })
    syncReviewsPolling()
    startSnippetProgressPolling(reviewId)
    ElMessage.success(statusMessage)
  } catch (error) {
    stopSnippetProgressPolling()
    snippetReviewState.value = null
    ElMessage.error(`文本片段审核失败: ${getAPIErrorMessage(error, '创建审核任务失败')}`)
  } finally {
    snippetSubmitting.value = false
  }
}

async function stopSnippetReview() {
  try {
    await ElMessageBox.confirm('停止后本次结果作废，需重新开始。是否继续?', '停止审核', {
      confirmButtonText: '停止', cancelButtonText: '取消', type: 'warning'
    })
  } catch { return }
  const reviewId = snippetReviewState.value?.review_id
  if (!reviewId) {
    ElMessage.warning('没有正在进行的审核任务')
    return
  }
  try {
    await reviewAPI.cancel(reviewId)
    stopSnippetProgressPolling()
    snippetReviewState.value = {
      ...(snippetReviewState.value || {}),
      review_id: reviewId,
      status: 'cancelled',
      progress: 0,
      message: '审核已停止'
    }
    ElMessage.success('审核已停止')
    syncReviewsPolling()
  } catch (error) {
    ElMessage.error(getAPIErrorMessage(error, '停止审核失败'))
  }
}

function clearSnippetEditor() {
  if (snippetSubmitting.value || snippetReviewState.value?.status === 'running') return
  stopSnippetProgressPolling()
  snippetText.value = ''
  snippetDocumentId.value = null
  snippetReviewState.value = null
  snippetPreviewIssues.value = []
  snippetPreviewReviewId.value = null
  snippetPreviewError.value = false
}

function openSnippetIssues() {
  const reviewId = snippetStatus.value?.review_id
  if (!reviewId) {
    ElMessage.warning('暂无审核结果')
    return
  }
  openIssueDialog({
    id: reviewId,
    mode: snippetStatus.value?.mode || `snippet:${reviewMode.value}`,
    status: snippetStatus.value?.status
  })
}

async function stopReview(documentId) {
  try {
    await ElMessageBox.confirm('停止后本次结果作废，需重新开始。是否继续?', '停止审核', {
      confirmButtonText: '停止', cancelButtonText: '取消', type: 'warning'
    })
  } catch { return }
  const reviewId = docReviewStatus[documentId]?.review_id
  if (!reviewId) {
    ElMessage.warning('没有正在进行的审核任务')
    return
  }
  try {
    await reviewAPI.cancel(reviewId)
    const current = docReviewStatus[documentId] || {}
    docReviewStatus[documentId] = {
      ...current,
      review_id: reviewId,
      status: 'cancelled',
      progress: 0,
      message: '审核已停止'
    }
    ElMessage.success('审核已停止')
    if (currentView.value === 'documents') {
      await loadDocuments()
    } else {
      await loadReviews()
    }
    syncReviewsPolling()
  } catch (error) {
    ElMessage.error(getAPIErrorMessage(error, '停止审核失败'))
  }
}

function isTemporaryDocumentId(documentId) {
  return String(documentId || '').startsWith('uploading-')
}

function canStartReview(document) {
  if (!document || isTemporaryDocumentId(document.id)) return false
  if (reviewMode.value === 'hybrid' && (providerLoading.value || availableModels.value.length === 0 || !selectedProvider.value)) return false
  return docReviewStatus[document.id]?.status !== 'running'
}

async function loadReviewIssues(reviewId) {
  try {
    const response = await reviewAPI.getIssues(reviewId, { scope: 'all' })
    const data = response.data || []
    issues.value = data
    taskIssues[reviewId] = data
    if (!rowFilters[reviewId]) {
      rowFilters[reviewId] = { keyword: '', severity: '', category: '' }
    }
  } catch (error) {
    taskIssues[reviewId] = []
    ElMessage.error('加载问题列表失败')
  }
}

// 行展开时加载问题列表
async function handleRowExpand(row, expandedRows) {
  if (!row) return
  if (taskIssues[row.id] === undefined) {
    await loadReviewIssues(row.id)
  }
}

// 计算任务问题统计
function computeIssueStats(issueList) {
  const stats = { fatal: 0, serious: 0, general: 0, suggestion: 0 }
  issueList.forEach(issue => {
    if (stats[issue.severity] !== undefined) stats[issue.severity]++
  })
  return [
    { label: '致命', value: stats.fatal, class: 'stat-fatal' },
    { label: '严重', value: stats.serious, class: 'stat-serious' },
    { label: '一般', value: stats.general, class: 'stat-general' },
    { label: '建议', value: stats.suggestion, class: 'stat-suggestion' }
  ]
}

function emptyJudgmentStats() {
  return { confirmed: 0, false_positive: 0, pending: 0, manual: 0, visible: 0, hold: 0 }
}

function computeJudgmentStats(issueList) {
  const stats = emptyJudgmentStats()
  for (const issue of issueList || []) {
    const visibility = issueVisibility(issue)
    if (visibility === 'hold') {
      stats.hold++
      continue
    }
    if (visibility !== 'visible') continue
    stats.visible++
    const status = String(issue.status || 'pending').toLowerCase()
    if (issue.source === 'manual') stats.manual++
    if (status === 'confirmed') stats.confirmed++
    else if (status === 'false_positive') stats.false_positive++
    else if (status !== 'ignored') stats.pending++
  }
  return stats
}

function reviewListVisibleCount(row) {
  const stats = judgmentStats.value?.[row?.id]
  if (stats && stats.visible != null) return Number(stats.visible) || 0
  if (stats) {
    return (Number(stats.confirmed) || 0) + (Number(stats.false_positive) || 0) + (Number(stats.pending) || 0)
  }
  return Number(row?.total_issues || 0)
}

function reviewListHoldCount(row) {
  const stats = judgmentStats.value?.[row?.id]
  if (stats && stats.hold != null) return Number(stats.hold) || 0
  return 0
}

// 筛选任务问题
function filterTaskIssues(taskId) {
  const list = taskIssues[taskId] || []
  const filter = rowFilters[taskId] || { keyword: '', severity: '', category: '' }
  let result = [...list]
  if (filter.keyword) {
    const kw = filter.keyword.toLowerCase()
    result = result.filter(issue =>
      (issue.original_text && issue.original_text.toLowerCase().includes(kw)) ||
      (issue.context && issue.context.toLowerCase().includes(kw)) ||
      (issue.chapter && issue.chapter.toLowerCase().includes(kw))
    )
  }
  if (filter.severity) {
    result = result.filter(issue => issue.severity === filter.severity)
  }
  if (filter.category) {
    result = result.filter(issue => issue.category === filter.category)
  }
  return result.filter(issue => issueVisibility(issue) === 'visible')
}

function resetRowFilter(taskId) {
  if (rowFilters[taskId]) {
    rowFilters[taskId].keyword = ''
    rowFilters[taskId].severity = ''
    rowFilters[taskId].category = ''
  }
}

function exportTaskReport(row) {
  try {
    const taskId = row.id
    const taskIssuesList = taskIssues[taskId] || []
    const visibleIssues = taskIssuesList.filter(issue => issueVisibility(issue) === 'visible')
    const holdIssues = taskIssuesList
      .filter(issue => issueVisibility(issue) === 'hold')
      .sort((left, right) => String(left.category || '未分类').localeCompare(String(right.category || '未分类')))
    const stats = computeIssueStats(visibleIssues)

    let html = `<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8">
<title>审核报告 - ${row.document_name || ''}</title>
<style>body{font-family:"Microsoft YaHei",Arial,sans-serif;margin:30px}
.header{text-align:center;margin-bottom:30px;border-bottom:2px solid #333;padding-bottom:20px}
.report-info{display:grid;grid-template-columns:repeat(2,1fr);gap:10px;margin-bottom:20px;padding:15px;background:#f8f9fa;border-radius:8px}
.stats-row{display:flex;gap:20px;margin-bottom:20px}
.stat-item{padding:8px 16px;border-radius:20px;font-weight:bold}
.stat-fatal{background:#fef0f0;color:#dc3545}
.stat-serious{background:#fff7ed;color:#fd7e14}
.stat-general{background:#fffbeb;color:#ffc107}
.stat-suggestion{background:#ecfdf5;color:#10b981}
table{width:100%;border-collapse:collapse;margin-top:20px}
th,td{border:1px solid #ddd;padding:12px;text-align:left}
th{background:#f8f9fa;font-weight:bold}
.issue-row:hover{background:#f8f9fa}
.context-text{font-size:13px;color:#666}
</style></head><body>
<div class="header"><h1>智能技术文档审核报告</h1>
<p>生成时间：${new Date().toLocaleString('zh-CN')}</p></div>
<div class="report-info">
<div><strong>任务 ID：</strong>${row.id}</div>
<div><strong>文档名称：</strong>${row.document_name || '-'}</div>
<div><strong>审核模式：</strong>${row.mode || '-'}</div>
<div><strong>审核状态：</strong>${row.status === 'completed' ? '已完成' : row.status === 'failed' ? '失败' : row.status === 'cancelled' ? '已停止' : '进行中'}</div>
<div><strong>问题总数：</strong>${row.total_issues || 0}</div>
<div><strong>创建时间：</strong>${formatDateTime(row.created_at)}</div>
</div>
<h2>问题统计</h2><div class="stats-row">`
    stats.forEach(s => {
      html += `<span class="stat-item stat-${s.class.split('-')[1]}">${s.label}: ${s.value}</span>`
    })
    html += `</div><h2>问题详情</h2><table><thead><tr>
<th>级别</th><th>分类</th><th>章节</th><th>原文</th><th>上下文</th><th>修改建议</th><th>审核依据</th></tr></thead><tbody>`

    filterTaskIssues(taskId)
      .forEach(issue => {
      html += `<tr class="issue-row"><td>${getSeverityLabel(issue.severity)}</td>
<td>${issue.category || '-'}</td><td>${issue.chapter || '-'}</td>
<td>${issue.original_text || '-'}</td>
<td class="context-text">${issue.context || '-'}</td>
<td>${issue.suggestion || '-'}</td><td>${issue.audit_basis || '-'}</td></tr>`
    })

    html += '</tbody></table>'
    if (holdIssues.length) {
      html += '<h2>待裁定疑点</h2><table><thead><tr>'
      html += '<th>级别</th><th>分类</th><th>章节</th><th>原文</th><th>上下文</th><th>修改建议</th><th>审核依据</th>'
      html += '</tr></thead><tbody>'
      holdIssues.forEach(issue => {
        html += `<tr class="issue-row"><td>${getSeverityLabel(issue.severity)}</td>
<td>${issue.category || '-'}</td><td>${issue.chapter || '-'}</td>
<td>${issue.original_text || '-'}</td>
<td class="context-text">${issue.context || '-'}</td>
<td>${issue.suggestion || '-'}</td><td>${issue.audit_basis || '-'}</td></tr>`
      })
      html += '</tbody></table>'
    }
    html += '</body></html>'

    const blob = new Blob([html], { type: 'text/html' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `audit_report_${row.id}_${new Date().toISOString().slice(0, 10)}.html`
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    URL.revokeObjectURL(url)
    ElMessage.success('报告导出成功')
  } catch (error) {
    ElMessage.error('导出失败: ' + error.message)
  }
}

function resultButtonLabel(fileType) {
  if (fileType === 'docx') return '批注Word'
  if (fileType === 'xlsx') return '下载Excel'
  return '下载结果'
}

function reviewModeLabel(mode) {
  return {
    rule: '快速审核',
    hybrid: '完整审核',
    ai: 'AI审核',
    'compare:both': '对比审核',
    'compare:bilingual': '中英对照审核',
    'snippet:rule': '文本片段审核',
    'snippet:hybrid': '文本片段审核'
  }[mode] || mode || '-'
}

function sourceLabel(source) {
  return {
    rule: '规则',
    ai: 'AI',
    spellcheck: '拼写',
    term: '术语',
    grammar: '语法',
    manual: '人工',
    excel: 'Excel'
  }[source] || source || '-'
}

function canViewReviewIssues(row) {
  if (row?.status === 'completed') return true
  return row?.status === 'failed' && Number(row.total_issues || 0) > 0
}

function reviewFailureHint(row) {
  if (row?.status !== 'failed') return ''
  return reviewFailureMessage(row)
}

function compareLevelTagType(level) {
  return {
    P0: 'danger',
    P1: 'warning',
    P2: 'info',
    一致: 'success'
  }[level] || 'info'
}

function shouldShowDownloadResult(row) {
  if (String(row?.mode || '').startsWith('compare:')) return false
  if (String(row?.mode || '').startsWith('snippet:')) return false
  const fileType = String(row?.document_file_type || '').toLowerCase()
  return fileType !== 'md' && fileType !== 'pdf'
}

function parseMaybeJson(value) {
  if (typeof value !== 'string') return null
  const text = value.trim()
  if (!text || (text[0] !== '{' && text[0] !== '[')) return null
  try {
    return JSON.parse(text)
  } catch {
    return null
  }
}

function reviewFailureMessage(review) {
  if (!review) return ''
  const progressMessage = review?.progress?.message
  const parsedProgress = parseMaybeJson(progressMessage)
  if (parsedProgress && typeof parsedProgress === 'object') {
    const text = String(parsedProgress.message || parsedProgress.step || '').trim()
    if (text) return text
  } else if (progressMessage) {
    const text = String(progressMessage).trim()
    if (text) return text
  }
  const errorMessage = String(review?.error_message || '').trim()
  if (errorMessage) return errorMessage
  const parsedSummary = parseMaybeJson(review?.summary)
  if (parsedSummary && typeof parsedSummary === 'object') {
    const text = String(parsedSummary.message || parsedSummary.step || '').trim()
    if (text) return text
  }
  return String(review?.summary || '').trim()
}

function issuePositionMeta(issue) {
  const parsed = parseMaybeJson(issue?.position)
  return parsed && typeof parsed === 'object' ? parsed : {}
}

function issuePageNumber(issue) {
  const top = Number(issue?.page_number || issue?.page || issue?.page_no)
  if (Number.isFinite(top) && top > 0) return top
  const meta = issuePositionMeta(issue)
  const nested = Number(meta.page_number || meta.page || meta.page_no)
  if (Number.isFinite(nested) && nested > 0) return nested
  return null
}

function issuePageLabel(issue) {
  const page = issuePageNumber(issue)
  return page ? `第${page}页` : ''
}

function parseBBox(raw) {
  if (!raw) return null
  let value = raw
  if (typeof value === 'string') {
    try {
      value = JSON.parse(value)
    } catch {
      return null
    }
  }
  if (value && !Array.isArray(value) && typeof value === 'object') {
    value = value.bbox || value.rect || null
  }
  if (!Array.isArray(value) || value.length < 4) return null
  const box = value.slice(0, 4).map((item) => Number(item))
  if (!box.every(Number.isFinite)) return null
  if (box[2] <= box[0] || box[3] <= box[1]) return null
  return box
}

function issueBBox(issue) {
  if (!issue) return null
  const direct = parseBBox(issue.anchor_bbox)
  if (direct) return direct
  const meta = issuePositionMeta(issue)
  const positionObject = meta.position_object || {}
  const anchor = meta.anchor || {}
  return parseBBox(meta.bbox)
    || parseBBox(meta.rect)
    || parseBBox(anchor.bbox)
    || parseBBox(positionObject.bbox)
}

function issueHasBBox(issue) {
  return Boolean(issueBBox(issue))
}

function issueVisualVerification(issue) {
  const meta = issuePositionMeta(issue)
  const raw = meta.visual_verification
  if (!raw) return null
  if (typeof raw === 'object') return raw
  return parseMaybeJson(raw)
}

function issuePdfFocusKey(issue) {
  if (!issue) return ''
  return String(issue.id ?? issue.__rowKey ?? issue.key ?? '')
}

const currentReviewIsPdf = computed(() => {
  const fromReport = String(currentReport.value?.document_file_type || '').toLowerCase()
  if (fromReport) return fromReport === 'pdf'
  const fromReview = reviews.value.find(item => item.id === currentTaskId.value)
  return String(fromReview?.document_file_type || '').toLowerCase() === 'pdf'
})

const issuePdfOverlays = computed(() => {
  const list = taskIssues[currentTaskId.value] || []
  const overlays = []
  for (const issue of list) {
    const page = issuePageNumber(issue)
    if (!page) continue
    const key = issuePdfFocusKey(issue)
    const bbox = issueBBox(issue)
    if (bbox) {
      overlays.push({
        key: `anchor-${key}`,
        page,
        bbox,
        kind: 'anchor',
        label: key === issuePdfHighlightKey.value ? `#${key} ${issue.category || ''}`.trim() : ''
      })
    }
    const visual = issueVisualVerification(issue)
    const visualBBox = parseBBox(visual?.bbox)
    if (!bbox && visualBBox) {
      overlays.push({
        key: `visual-${key}`,
        page: Number(visual?.evidence_page || page),
        bbox: visualBBox,
        kind: 'visual',
        label: key === issuePdfHighlightKey.value ? '视觉证据区域' : ''
      })
    }
  }
  return overlays
})

// 章节字段是否像正文句子/图注（不是真章节标题）——与报告 _is_prose_chapter_text 对齐。
function isProseChapterText(text) {
  const s = String(text || '').replace(/\s+/g, ' ').trim()
  if (!s) return false
  // 句尾标点：真章节标题不带；FAQ 问句走大纲路径不经过这里。
  if (/[。！？!?；;.!]$/.test(s)) return true
  if (/图中标\S*部件|参考第\s*\d+\s*页|按下此按钮|连接电源电缆|可打开或关闭|均为\S+部件|详细说明参考/.test(s)) return true
  // 纯代号编号行（"3 FUSE2 FUSE1 ON"）：编号后全大写代号。
  const m = s.match(/^\d{1,2}\s+(.+)$/)
  if (m && s.length <= 25 && /^[A-Z0-9\s]+$/.test(m[1])) return true
  return false
}

// 章节标题形态是否可信——与报告 _chapter_form_trusted / _chapter_title_usable 对齐。
// 放行：多级编号、Chapter/Section、第N章、Step N、【小节】、单级编号标题、标准章节词。
// 拒绝：样板句（For Research Use Only 等）、表格行、图注视图、正文句子。
function chapterFormTrusted(text) {
  let s = String(text || '').replace(/\s+/g, ' ').trim()
  if (!s || s.length > 80) return false
  if (/^(?:contents|table of contents|目录|index|索引)$/i.test(s)) return false
  if (/for research use only|research use only|for in vitro diagnostic|all rights reserved|版权所有|仅供科研|印刷|printed in/i.test(s)) return false
  if (/^[\d\s.．]+$/.test(s)) return false
  if (/^(?:top|front|rear|back|left|right|side|bottom|exploded|axonometric)\s+view|^(?:前视图|后视图|俯视图|仰视图|左视图|右视图|爆炸图|轴测图|结构示意图)/i.test(s)) return false
  if (s.length >= 10 && /使用说明书|操作手册|产品说明书|user manual|user guide|instruction manual/i.test(s)) return false
  if (isProseChapterText(s)) return false
  if (s.length <= 12 && /[×%‰]/.test(s)) return false
  if (/[,;，；]/.test(s) && (s.match(/[A-Za-z]+/g) || []).length >= 4) return false
  // 带页码尾巴的脏值（"7 软件激活 9"）：剥掉尾巴再判形态。
  s = s.replace(/\s+\d{1,3}$/, '').trim()
  if (!s) return false
  if (/^\d+\.\d+(?:\.\d+)*(?:[\).])?\s+\S/.test(s)) return true
  if (/^(?:Chapter|Section)\b/i.test(s)) return true
  if (/^第\s*\d+\s*[章节篇]/.test(s)) return true
  if (/^Step\s*\d+(?:\.\d+)*\b/i.test(s)) return true
  if (/^[【\[]([^】\]]{2,40})[】\]]$/.test(s)) return true
  // 单级编号标题（"9 命令速查"）：排除单位行（"1 EA 1 EA"）与物料号行。
  const m = s.match(/^(\d{1,2})[\s、.．]+(\S.*)$/)
  if (m && s.length <= 40) {
    const token = m[2].trim()
    const first = token ? token.split(' ')[0] : ''
    if (first
      && !/^[A-Za-z]{1,3}$/.test(first)
      && !/Test\/Kit|Cat\.?\s*No|\d{3}-\d{6}/i.test(s)
      && (/^[\u4e00-\u9fff]/.test(token) || first.length >= 4)) {
      return true
    }
  }
  const exactTitles = ['introduction', 'overview', 'preface', 'appendix', 'contents', 'index', 'maintenance', 'installation', 'operation', 'storage', 'transport', 'disposal', 'safety', 'specifications', 'principle', 'materials', 'equipment', 'limitations', '前言', '概述', '简介', '附录', '目录', '安全', '安装', '操作', '维护', '保养', '储存', '存储', '运输', '废弃', '规格', '原理', '材料', '设备', '限制', '术语']
  const low = s.toLowerCase().replace(/^[\s:：\-—]+|[\s:：\-—]+$/g, '')
  if (exactTitles.includes(low)) return true
  if (s.length <= 50 && (s.match(/[A-Za-z]+/g) || []).length <= 8) {
    const standardWords = ['intended use', 'intended purpose', 'instructions for use', 'revision history', 'ordering information', 'troubleshooting', 'technical specification', 'system overview', 'about this guide', 'about the manual', 'symbols and conventions', '预期用途', '预期使用', '预期目的', '注意事项', '警示说明', '主要组成', '组成清单', '故障排除', '故障诊断', '技术参数', '性能参数', '规格参数', '符号说明', '符号定义', '修订记录', '版本记录', '订购信息', '免责声明', '常见问题', '使用说明', '操作说明', '安装说明', '维护保养', '储存条件', '运输条件', '废弃处理', '安全须知', '安全信息']
    const lowered = s.toLowerCase()
    if (standardWords.some((w) => lowered.includes(w))) return true
  }
  return false
}

function issueChapterLabel(issue) {
  const chapter = String(issue?.chapter || '').trim()
  const pageText = issuePageLabel(issue)
  // 与报告 _report_location 同口径：多级编号 / Chapter / 标准章节词（Safety 等）都可信，
  // 仅过滤表格片段、图注、正文句子与样板句，避免详情页把合法章节砍成纯页码。
  const trustworthy = chapter && chapterFormTrusted(chapter)
  if (trustworthy) return pageText ? `${chapter}（${pageText}）` : chapter
  return pageText || '-'
}

function issueHasFlag(issue, flag) {
  if (issue && issue[flag]) return true
  return Boolean(issuePositionMeta(issue)[flag])
}

function issueVisibility(issue) {
  const explicit = String(issue?.visibility || '').trim().toLowerCase()
  return explicit || 'visible'
}

function issueRowClassName({ row }) {
  const key = issuePdfFocusKey(row)
  return key && key === issuePdfHighlightKey.value ? 'issue-row-focused' : ''
}

function releaseIssuePdfSource() {
  if (issuePdfSourceUrl.value) {
    try {
      URL.revokeObjectURL(issuePdfSourceUrl.value)
    } catch (e) {}
  }
  issuePdfSourceUrl.value = ''
  issuePdfSourceName.value = ''
  issuePdfSourceError.value = ''
  issuePdfHighlightPage.value = 0
  issuePdfHighlightKey.value = ''
}

async function ensureIssuePdfSource() {
  if (!currentTaskId.value || !currentReviewIsPdf.value) return false
  if (issuePdfSourceUrl.value || issuePdfSourceLoading.value) return Boolean(issuePdfSourceUrl.value)
  issuePdfSourceLoading.value = true
  issuePdfSourceError.value = ''
  try {
    const response = await reviewAPI.getSourcePdf(currentTaskId.value)
    const blob = response?.data instanceof Blob
      ? response.data
      : new Blob([response?.data || ''], { type: 'application/pdf' })
    issuePdfSourceUrl.value = URL.createObjectURL(blob)
    const report = currentReport.value || reviews.value.find(item => item.id === currentTaskId.value)
    issuePdfSourceName.value = String(report?.document_name || 'document.pdf')
    return true
  } catch (error) {
    issuePdfSourceError.value = await getBlobErrorMessage(error, 'PDF 加载失败')
    return false
  } finally {
    issuePdfSourceLoading.value = false
  }
}

async function toggleIssuePdfPreview() {
  if (!currentReviewIsPdf.value) return
  issuePdfPreviewVisible.value = !issuePdfPreviewVisible.value
  if (issuePdfPreviewVisible.value) {
    await ensureIssuePdfSource()
  }
}

async function focusIssueOnPdf(issue) {
  const page = issuePageNumber(issue)
  if (!page) {
    ElMessage.info('该问题没有页码定位信息')
    return
  }
  issuePdfPreviewVisible.value = true
  issuePdfHighlightPage.value = page
  issuePdfHighlightKey.value = issuePdfFocusKey(issue)
  await ensureIssuePdfSource()
}

function onIssueRowClick(row) {
  if (!currentReviewIsPdf.value) return
  if (issuePageNumber(row)) {
    focusIssueOnPdf(row)
  }
}

function onIssuePdfLoaded(info) {
  const total = Number(info?.totalPages || 0)
  if (!total) return
  if (issuePdfHighlightPage.value > total) {
    issuePdfHighlightPage.value = total
  }
}

function issueOccurrenceCount(issue) {
  const count = Number(issuePositionMeta(issue).count || issue?.count || 1)
  return Number.isFinite(count) && count > 1 ? count : 0
}

function issueClusterHint(issue) {
  const meta = issuePositionMeta(issue)
  const positions = Array.isArray(meta.positions) ? meta.positions : []
  if (positions.length < 2 && issueOccurrenceCount(issue) < 2) return ''
  const chapters = []
  positions.forEach((item) => {
    const chapter = String(item?.chapter || '').trim()
    if (chapter && !chapters.includes(chapter)) chapters.push(chapter)
  })
  if (chapters.length) return `分布于：${chapters.slice(0, 6).join('、')}`
  const count = issueOccurrenceCount(issue) || positions.length
  return count > 1 ? `全文共 ${count} 处` : ''
}

function reviewProgressText(progress) {
  const parsed = parseMaybeJson(progress?.message)
  if (parsed && typeof parsed === 'object') {
    return parsed.message || parsed.step || '审核进行中...'
  }
  return progress?.message || progress?.step || '审核进行中...'
}

function reviewFailureText(review) {
  return reviewFailureMessage(review) || '审核失败'
}

function reviewCompletionText(review) {
  const parsed = parseMaybeJson(review?.summary ?? review?.message)
  if (String(review?.mode || '').startsWith('compare:')) {
    const total = parsed?.total_issue_count ?? review?.total_issues ?? 0
    return `对比完成，共 ${total} 项差异`
  }
  const matchedTotal = typeof review?.message === 'string'
    ? review.message.match(/(\d+)\s*个问题/)
    : null
  const total = parsed?.total ?? review?.total_issues ?? (matchedTotal ? Number(matchedTotal[1]) : 0)
  const prefix = parsed?.cache_hit ? '缓存命中，' : ''
  return `${prefix}审核完成，共 ${total} 个问题`
}

function reviewStatusText(statusInfo) {
  if (!statusInfo) return '未审核'
  if (statusInfo.status === 'completed') {
    return reviewCompletionText(statusInfo)
  }
  if (statusInfo.status === 'failed') {
    return reviewFailureText(statusInfo)
  }
  if (statusInfo.status === 'cancelled') {
    return '审核已停止'
  }
  return reviewProgressText(statusInfo)
}

// 打开问题详情弹窗
async function openIssueDialog(row) {
  currentTaskId.value = row.id
  currentReport.value = row
  releaseIssuePdfSource()
  issuePdfPreviewVisible.value = String(row?.document_file_type || '').toLowerCase() === 'pdf'
  issueFilter.keyword = ''
  issueFilter.category = ''
  issueFilter.status = ''
  issueFilter.severity = ''
  issueFilter.source = ''
  issueViewTab.value = 'visible'
  selectedIssueIds.value = []
  issuePage.value = 1
  showAuditTraces.value = false
  auditTraces.value = []
  coverageData.value = null
  showCoverage.value = false
  terminologyData.value = null
  showTerminology.value = false
  issueDialogVisible.value = true
  await loadReviewIssues(row.id)
  if (issuePdfPreviewVisible.value) {
    ensureIssuePdfSource()
  }
  loadAuditTraces(row.id)
  loadCoverage(row.id)
  loadTerminology(row.id)
  loadReviewObservations(row.id)
}

// 通过文档ID打开问题详情弹窗
async function openIssueDialogByDoc(documentId) {
  const status = docReviewStatus[documentId]
  if (!status || !status.review_id) {
    ElMessage.warning('暂无审核结果')
    return
  }
  const reviewId = status.review_id
  currentTaskId.value = reviewId
  releaseIssuePdfSource()
  const matchedReview = reviews.value.find(item => item.id === reviewId)
  currentReport.value = matchedReview || currentReport.value
  issuePdfPreviewVisible.value = String(matchedReview?.document_file_type || '').toLowerCase() === 'pdf'
  if (issuePdfPreviewVisible.value) {
    ensureIssuePdfSource()
  }
  issueFilter.keyword = ''
  issueFilter.category = ''
  issueFilter.status = ''
  issueFilter.severity = ''
  issueFilter.source = ''
  issueViewTab.value = 'visible'
  selectedIssueIds.value = []
  issuePage.value = 1
  showAuditTraces.value = false
  auditTraces.value = []
  coverageData.value = null
  showCoverage.value = false
  terminologyData.value = null
  showTerminology.value = false
  issueDialogVisible.value = true
  await loadReviewIssues(reviewId)
  loadAuditTraces(reviewId)
  loadCoverage(reviewId)
  loadTerminology(reviewId)
  loadReviewObservations(reviewId)
}

async function loadAuditTraces(reviewId) {
  try {
    const response = await reviewAPI.getTraces(reviewId)
    auditTraces.value = response.data?.traces || []
  } catch (e) {
    console.log('AI调用追踪加载失败:', e)
    auditTraces.value = []
  }
}

async function loadCoverage(reviewId) {
  try {
    const response = await reviewAPI.getCoverage(reviewId)
    coverageData.value = response.data
  } catch (e) {
    console.log('审核覆盖率加载失败:', e)
    coverageData.value = null
  }
}

async function loadTerminology(reviewId) {
  try {
    const response = await reviewAPI.getTerminology(reviewId)
    terminologyData.value = response.data
  } catch (e) {
    console.log('术语匹配率分析加载失败:', e)
    terminologyData.value = null
  }
}

function observationExtra(item) {
  const normalize = (value) => String(value || '').replace(/\s+/g, '').replace(/[。．.]+$/g, '')
  const title = normalize(item?.title)
  const description = normalize(item?.description)
  if (!description || description === title) return ''
  if (title && (description.startsWith(title) || title.startsWith(description))) return ''
  return item.description
}

async function loadReviewObservations(reviewId) {
  reviewObservations.value = []
  try {
    const response = await reviewAPI.get(reviewId)
    const summary = parseMaybeJson(response.data?.summary) || {}
    const items = Array.isArray(summary.observations) ? summary.observations : []
    reviewObservations.value = items.filter(item => item && (item.title || item.description))
  } catch (e) {
    reviewObservations.value = []
  }
}

async function openParsedTextDialog() {
  if (!currentTaskId.value) {
    ElMessage.warning('请先打开审核任务')
    return
  }
  parsedTextDialogVisible.value = true
  parsedTextLoading.value = true
  try {
    const response = await reviewAPI.getParsedText(currentTaskId.value)
    parsedTextMeta.value = response.data || null
    parsedTextContent.value = response.data?.content || ''
  } catch (error) {
    ElMessage.error(`加载解析文本失败: ${getAPIErrorMessage(error)}`)
  } finally {
    parsedTextLoading.value = false
  }
}

async function compareGoldAnswer(options) {
  if (!currentTaskId.value) {
    ElMessage.warning('请先打开审核任务')
    return
  }
  const file = options.file
  if (!file || !/\.xlsx?$/i.test(file.name || '')) {
    ElMessage.warning('请上传 Excel 标准答案文件')
    return
  }
  goldCompareDialogVisible.value = true
  goldCompareLoading.value = true
  goldCompareResult.value = null
  try {
    const response = await reviewAPI.compareGold(currentTaskId.value, file)
    goldCompareResult.value = response.data
    ElMessage.success('标准答案对比完成')
  } catch (error) {
    ElMessage.error(`标准答案对比失败: ${getAPIErrorMessage(error)}`)
  } finally {
    goldCompareLoading.value = false
  }
}

async function downloadReviewResultByDoc(document) {
  const status = docReviewStatus[document.id]
  if (!status || !status.review_id) {
    ElMessage.warning('暂无审核结果')
    return
  }
  await downloadReviewResult({
    id: status.review_id,
    document_name: document.filename,
    document_file_type: document.file_type
  })
}

// 单个问题判定
async function judgeSingle(issue, status) {
  try {
    const response = await reviewAPI.updateIssue(issue.id, status)
    Object.assign(issue, response.data)
    ElMessage.success(`已标记为${statusLabel(status)}`)
  } catch (err) {
    ElMessage.error('判定失败: ' + (err.response?.data?.detail || err.message))
  }
}

function normalizeIssueText(text) {
  return String(text || '').replace(/\s+/g, ' ').trim().toLowerCase()
}

function similarIssueSignature(issue) {
  return [
    normalizeIssueText(issue.rule),
    normalizeIssueText(issue.category),
    normalizeIssueText(issue.suggestion || issue.description)
  ].join('|')
}

async function markSimilarIssuesFalsePositive(issue) {
  const signature = similarIssueSignature(issue)
  const similarIssues = filteredDialogIssues.value.filter(item => {
    const status = item.status || 'pending'
    return status === 'pending' && similarIssueSignature(item) === signature
  })

  if (similarIssues.length === 0) {
    ElMessage.info('没有待处理的同类问题')
    return
  }

  try {
    await ElMessageBox.confirm(`将 ${similarIssues.length} 条同类问题标记为误报, 是否继续?`, '同类误报', {
      confirmButtonText: '确认', cancelButtonText: '取消', type: 'warning'
    })
  } catch { return }

  try {
    const ids = similarIssues.map(item => item.id)
    const judgments = ids.map(id => ({ issue_id: id, status: 'false_positive' }))
    const res = await reviewAPI.batchJudge(currentTaskId.value, judgments)
    await loadReviewIssues(currentTaskId.value)
    ElMessage.success(`已标记 ${res.data.updated} 条同类问题为误报`)
  } catch (err) {
    ElMessage.error('同类误报失败: ' + (err.response?.data?.detail || err.message))
  }
}

function escapeRegexLiteral(text) {
  return String(text || '').replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

function nextReviewRuleNo() {
  const now = new Date()
  const stamp = [
    String(now.getFullYear()).slice(2),
    String(now.getMonth() + 1).padStart(2, '0'),
    String(now.getDate()).padStart(2, '0'),
    String(now.getHours()).padStart(2, '0'),
    String(now.getMinutes()).padStart(2, '0'),
    String(now.getSeconds()).padStart(2, '0')
  ].join('')
  return `REV-${stamp}`
}

function openTransferRuleDialog(issue) {
  transferRuleSourceIssue.value = issue
  const originalText = issue.original_text || ''
  const category = issue.category || '其他'
  transferRuleForm.value = {
    rule_no: nextReviewRuleNo(),
    category,
    description: issue.description || `${category}问题：${originalText || issue.context || ''}`,
    regex: originalText ? escapeRegexLiteral(originalText) : '',
    example: originalText || issue.context || '',
    suggestion: issue.suggestion || '',
    audit_basis: issue.audit_basis || '审核确认问题转入',
    language: /[\u4e00-\u9fa5]/.test(`${originalText} ${issue.context || ''}`) ? 'both' : 'en'
  }
  transferRuleDialogVisible.value = true
}

async function saveTransferredRule() {
  try {
    if (!transferRuleForm.value.rule_no) {
      ElMessage.error('请填写规则编号')
      return
    }
    if (!transferRuleForm.value.category) {
      ElMessage.error('请填写分类')
      return
    }
    if (!transferRuleForm.value.description) {
      ElMessage.error('请填写规则描述')
      return
    }
    await rulesAPI.create(transferRuleForm.value)
    if (transferRuleSourceIssue.value) {
      transferRuleSourceIssue.value.transferred_to_rule = true
    }
    transferRuleDialogVisible.value = false
    ElMessage.success('已转入规则库')
    if (currentView.value === 'rules') {
      await loadRules()
    }
  } catch (error) {
    ElMessage.error('转入规则库失败: ' + (error.response?.data?.detail || error.message))
  }
}

// 批量设置状态
async function batchSetStatus(status) {
  if (selectedIssueIds.value.length === 0) {
    ElMessage.warning('请先选择问题')
    return
  }
  try {
    const judgments = selectedIssueIds.value.map(id => ({ issue_id: id, status }))
    const res = await reviewAPI.batchJudge(currentTaskId.value, judgments)
    await loadReviewIssues(currentTaskId.value)
    ElMessage.success(`已更新 ${res.data.updated} 条问题为${statusLabel(status)}`)
  } catch (err) {
    ElMessage.error('批量判定失败: ' + (err.response?.data?.detail || err.message))
  }
}

// 一键确认所有未判定问题
async function batchConfirmAll(taskId) {
  if (!taskId) {
    ElMessage.warning('请先打开审核任务')
    return
  }

  const task = reviews.value.find(r => r.id === taskId)
  if (task && task.status !== 'completed') {
    ElMessage.warning('任务完成后才能一键确认')
    return
  }

  await loadReviewIssues(taskId)

  const list = taskIssues[taskId] || []
  const pending = list.filter(i => issueVisibility(i) === 'visible' && (!i.status || i.status === 'pending'))
  if (pending.length === 0) {
    ElMessage.info('没有待确认的问题')
    return
  }
  try {
    await ElMessageBox.confirm(`将确认 ${pending.length} 条问题为有效问题, 是否继续?`, '一键确认', {
      confirmButtonText: '确认', cancelButtonText: '取消', type: 'warning'
    })
  } catch { return }
  try {
    const judgments = pending.map(i => ({ issue_id: i.id, status: 'confirmed' }))
    const res = await reviewAPI.batchJudge(taskId, judgments)
    await loadReviewIssues(taskId)
    ElMessage.success(`已确认 ${res.data.updated} 条问题`)
  } catch (err) {
    ElMessage.error('批量确认失败: ' + (err.response?.data?.detail || err.message))
  }
}

function csvCell(value) {
  let text = value == null ? '' : String(value)
  if (/^[=+\-@]/.test(text)) text = "'" + text
  return '"' + text.replace(/"/g, '""') + '"'
}

function exportFilteredIssuesCsv() {
  const headers = ['ID', '级别', '分类', '规则', '章节', '页码', '原文', '建议', '状态', 'visibility']
  const rows = (filteredDialogIssues.value || []).map(i => [
    i.id, i.severity, i.category, i.rule, i.chapter, i.page_number,
    i.original_text, i.suggestion, i.status, issueVisibility(i)
  ].map(csvCell).join(','))
  const csv = '\ufeff' + [headers.map(csvCell).join(','), ...rows].join('\r\n')
  const blob = new Blob([csv], { type: 'text/csv;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = `问题清单_任务${currentTaskId.value}_${new Date().toISOString().slice(0, 10)}.csv`
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  URL.revokeObjectURL(url)
}

// 导出 HTML 报告 (调用后端接口)
async function exportReviewHtml(taskId) {
  try {
    const res = await reviewAPI.exportHtml(taskId)
    const blob = new Blob([res.data], { type: 'text/html;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `审核报告_${taskId}_${new Date().toISOString().slice(0, 10)}.html`
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    URL.revokeObjectURL(url)
    ElMessage.success('报告导出成功')
  } catch (err) {
    ElMessage.error('导出失败: ' + (err.response?.data?.detail || err.message))
  }
}

async function downloadReviewResult(row) {
  try {
    const fileType = row.document_file_type || row.file_type || ''
    const res = await reviewAPI.exportResult(row.id)
    const blobType = fileType === 'docx'
      ? 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
      : fileType === 'xlsx'
        ? 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        : 'text/html;charset=utf-8'
    const blob = new Blob([res.data], { type: blobType })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    const baseName = (row.document_name || `task_${row.id}`).replace(/\.[^.]+$/, '')
    const suffix = fileType === 'docx' ? '.docx' : fileType === 'xlsx' ? '.xlsx' : '.html'
    link.download = `${baseName}_审核结果_${new Date().toISOString().slice(0, 10)}${suffix}`
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    URL.revokeObjectURL(url)
    ElMessage.success(fileType === 'docx' ? 'Word审核结果下载成功' : fileType === 'xlsx' ? 'Excel审核结果下载成功' : 'HTML审核报告导出成功')
  } catch (err) {
    ElMessage.error('导出失败: ' + (err.response?.data?.detail || err.message))
  }
}

function onRuleSelectionChange(rows) {
  selectedRules.value = rows.map(row => row.id)
}

function languageLabel(language) {
  return { cn: '中文', en: '英文', both: '中英通用' }[language] || language || '-'
}

function onIssueSelectionChange(rows) {
  selectedIssueIds.value = rows.map(r => r.id)
}

function severityTagType(sev) {
  return { fatal: 'danger', serious: 'warning', general: 'info', suggestion: 'success' }[sev] || 'info'
}
function severityLabel(sev) {
  return { fatal: '致命', serious: '严重', general: '一般', suggestion: '建议' }[sev] || sev || '-'
}
function statusTagType(s) {
  return { confirmed: 'success', false_positive: 'info', pending: 'warning' }[s || 'pending'] || 'warning'
}
function statusLabel(s) {
  return { confirmed: '已确认', false_positive: '误报' }[s] || '待确认'
}

// AI追踪面板辅助函数
function providerTagType(provider) {
  const p = (provider || '').toLowerCase()
  if (p.includes('qwen')) return ''
  if (p.includes('kimi')) return 'success'
  if (p.includes('deepseek')) return 'primary'
  return 'info'
}
function traceStatusTagType(status) {
  return { success: 'success', timeout: 'warning', error: 'danger', pending: 'info' }[status] || 'info'
}
function traceStatusLabel(status) {
  return { success: '成功', timeout: '超时', error: '失败', pending: '等待中' }[status] || status || '-'
}
function formatLatency(ms) {
  if (!ms && ms !== 0) return '-'
  if (ms < 1000) return `${ms}ms`
  if (ms < 60000) return `${(ms / 1000).toFixed(1)}s`
  return `${(ms / 60000).toFixed(1)}min`
}

// 覆盖率面板辅助函数
function coverageQualityType(score) {
  if (score >= 80) return 'success'
  if (score >= 60) return 'warning'
  return 'danger'
}
function terminologyQualityType(score) {
  if (score >= 80) return 'success'
  if (score >= 60) return 'warning'
  return 'danger'
}
function matchTypeTag(type) {
  return { perfect: 'success', fuzzy_high: '', fuzzy: 'warning', fuzzy_low: 'warning', partial: 'danger' }[type] || 'info'
}
function matchTypeLabel(type) {
  return { perfect: '100% 精确', fuzzy_high: '85-99%', fuzzy: '75-84%', fuzzy_low: '50-74%', partial: '<50%' }[type] || type
}
function severityColor(sev) {
  return { fatal: '#F56C6C', serious: '#E6A23C', general: '#409EFF', suggestion: '#909399' }[sev] || '#909399'
}
function severityLabelCN(sev) {
  return { fatal: '致命', serious: '严重', general: '一般', suggestion: '建议' }[sev] || sev || '-'
}

async function viewDocument(id) {
  try {
    await documentAPI.get(id)
    ElMessage.info('已加载文档信息')
  } catch (error) {
    ElMessage.error('查看失败')
  }
}

async function deleteDocument(id) {
  try {
    await ElMessageBox.confirm(
      '该文档将从文档列表移除。若已有审核任务，任务与报告会保留；若还没有审核任务，文档内容将被彻底删除且不可恢复。',
      '删除文档',
      { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning' }
    )
  } catch { return }
  try {
    await documentAPI.delete(id)
    loadDocuments()
    ElMessage.success('删除成功')
  } catch (error) {
    ElMessage.error('删除失败')
  }
}

function editRule(row) {
  editingRule.value = row
  ruleForm.value = {
    rule_no: row.rule_no || '',
    category: row.category || '',
    description: row.description || '',
    regex: row.regex || '',
    example: row.example || '',
    suggestion: row.suggestion || '',
    audit_basis: row.audit_basis || '',
    severity: row.severity || 'general',
    language: row.language || 'both'
  }
  showRuleDialog.value = true
}

function openRuleDialog() {
  editingRule.value = null
  ruleForm.value = { rule_no: '', category: '', description: '', regex: '', example: '', suggestion: '', audit_basis: '', severity: 'general', language: 'both' }
  showRuleDialog.value = true
}

async function saveRule() {
  try {
    if (!ruleForm.value.rule_no) {
      ElMessage.error('请填写规则编号')
      return
    }
    if (!ruleForm.value.category) {
      ElMessage.error('请填写分类')
      return
    }
    if (!ruleForm.value.description) {
      ElMessage.error('请填写规则描述')
      return
    }
    
    if (editingRule.value) {
      await rulesAPI.update(editingRule.value.id, ruleForm.value)
      ElMessage.success('更新成功')
    } else {
      await rulesAPI.create(ruleForm.value)
      ElMessage.success('添加成功')
    }
    showRuleDialog.value = false
    editingRule.value = null
    ruleForm.value = { rule_no: '', category: '', description: '', regex: '', example: '', suggestion: '', audit_basis: '', severity: 'general', language: 'both' }
    loadRules()
  } catch (error) {
    ElMessage.error('保存失败: ' + (error.response?.data?.detail || error.message))
  }
}

async function deleteRule(id) {
  try {
    await ElMessageBox.confirm('确定要删除这条规则吗？', '提示', {
      confirmButtonText: '确定',
      cancelButtonText: '取消'
    })
    await rulesAPI.delete(id)
    loadRules()
    ElMessage.success('删除成功')
  } catch (error) {
    if (error !== 'cancel') {
      ElMessage.error('删除失败')
    }
  }
}

async function batchDeleteRules() {
  try {
    await ElMessageBox.confirm(`确定要删除选中的 ${selectedRules.value.length} 条规则吗？`, '提示', {
      confirmButtonText: '确定',
      cancelButtonText: '取消'
    })
    await rulesAPI.batchDelete(selectedRules.value)
    selectedRules.value = []
    loadRules()
    ElMessage.success('批量删除成功')
  } catch (error) {
    if (error !== 'cancel') {
      ElMessage.error('删除失败')
    }
  }
}

async function exportRules() {
  try {
    const response = await rulesAPI.export()
    saveBlobResponse(response, `rules_export_${new Date().toISOString().slice(0, 10)}.xlsx`)
    ElMessage.success('导出成功')
  } catch (error) {
    ElMessage.error(`导出失败: ${await getBlobErrorMessage(error, '导出失败')}`)
  }
}

function handleSortChange({ prop, order }) {
  sortField.value = prop
  sortOrder.value = order === 'ascending' ? 'asc' : 'desc'
  
  rules.value.sort((a, b) => {
    let aVal = a[prop]
    let bVal = b[prop]
    
    if (typeof aVal === 'string') {
      aVal = aVal.toLowerCase()
      bVal = bVal.toLowerCase()
    }
    
    if (sortOrder.value === 'asc') {
      return aVal > bVal ? 1 : -1
    } else {
      return aVal < bVal ? 1 : -1
    }
  })
}

async function loadReport(id) {
  try {
    const report = reviews.value.find(r => r.id === id) || {}
    currentReport.value = report
    const response = await reviewAPI.getIssues(id, { scope: 'all' })
    issues.value = response.data || []
    showReport.value = true
  } catch (error) {
    ElMessage.error('加载报告失败')
  }
}

async function exportReport() {
  try {
    if (!currentReport.value?.id) {
      ElMessage.warning('当前没有可导出的审核任务')
      return
    }
    const response = await reviewAPI.exportHtml(currentReport.value.id)
    const blob = new Blob([response.data], { type: 'text/html;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    const baseName = (currentReport.value.document_name || `task_${currentReport.value.id}`).replace(/\.[^.]+$/, '')
    link.download = `${baseName}_审核报告_${new Date().toISOString().slice(0, 10)}.html`
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    URL.revokeObjectURL(url)
    ElMessage.success('报告导出成功')
  } catch (error) {
    ElMessage.error('导出失败: ' + error.message)
  }
}

function getSeverityType(severity) {
  const types = { fatal: 'danger', serious: 'warning', general: 'info', suggestion: 'success' }
  return types[severity] || 'info'
}

function getSeverityLabel(severity) {
  const labels = { fatal: '致命', serious: '严重', general: '一般', suggestion: '建议' }
  return labels[severity] || severity
}

function renderIssueContext(issue, mode = '') {
  if (String(mode || '').startsWith('compare:')) {
    return renderCompareIssueContext(issue)
  }
  return highlightOriginalText(issue?.context, issue?.original_text)
}

function renderIssueOriginalCell(issue, mode = '') {
  if (String(mode || '').startsWith('compare:')) {
    return renderCompareIssueContext(issue)
  }

  const originalText = normalizeDisplayText(issue?.original_text)
  const contextText = normalizeDisplayText(issue?.context)
  if (!originalText) {
    return highlightOriginalText(contextText, issue?.original_text)
  }
  const displayText = contextText && contextText.length > originalText.length
    ? contextText
    : originalText
  return `<div class="issue-original-main">${highlightOriginalText(displayText, originalText)}</div>`
}

function normalizeDisplayText(text) {
  return String(text || '').replace(/\s+/g, ' ').trim()
}

const currentTaskMode = computed(() => {
  const currentReview = reviews.value.find(item => item.id === currentTaskId.value)
  if (currentReview?.mode) return currentReview.mode
  if (snippetReviewState.value?.review_id === currentTaskId.value) {
    return snippetReviewState.value.mode || ''
  }
  return currentReport.value?.mode || ''
})

function renderCompareIssueContext(issue) {
  const entries = parseCompareIssueContext(issue?.context)
  const mainEntry = entries.find((item) => item.label === '主文档') || { label: '主文档', value: '-' }
  const referenceEntries = entries.filter((item) => item.label !== '主文档')
  const baseReference = referenceEntries.find((item) => item.value && item.value !== '-')?.value || ''
  const mainDiff = buildDiffMarkup(mainEntry.value, baseReference)
  const rows = [
    `<div class="compare-context-row main"><div class="compare-context-label">${escapeHtml(mainEntry.label)}</div><div class="compare-context-value">${mainDiff.mainHtml}</div></div>`
  ]
  for (const entry of referenceEntries) {
    const diff = buildDiffMarkup(mainEntry.value, entry.value)
    rows.push(`<div class="compare-context-row reference"><div class="compare-context-label">${escapeHtml(entry.label)}</div><div class="compare-context-value">${diff.referenceHtml}</div></div>`)
  }
  return `<div class="compare-context-block">${rows.join('')}</div>`
}

function parseCompareIssueContext(context) {
  const lines = String(context || '')
    .split(/\r?\n+/)
    .map((line) => line.trim())
    .filter(Boolean)

  const entries = []
  for (const line of lines) {
    const match = line.match(/^([^：:]+)[：:]\s*([\s\S]*)$/)
    if (!match) continue
    entries.push({
      label: match[1].trim(),
      value: (match[2] || '').trim() || '-'
    })
  }

  if (!entries.length) {
    return [{ label: '主文档', value: String(context || '').trim() || '-' }]
  }
  return entries
}

function buildDiffMarkup(mainText, referenceText) {
  const left = String(mainText || '').trim()
  const right = String(referenceText || '').trim()
  const prefixLength = commonPrefixLength(left, right)
  const suffixLength = commonSuffixLength(left, right, prefixLength)
  return {
    mainHtml: renderDiffText(left, prefixLength, suffixLength),
    referenceHtml: renderDiffText(right, prefixLength, suffixLength)
  }
}

function renderCompareMainValue(row) {
  const mainValue = String(row?.main_value || '').trim()
  const referenceValue = firstCompareReferenceValue(row)
  const diff = buildDiffMarkup(mainValue, referenceValue)
  return diff.mainHtml
}

function renderCompareReferenceValue(row, index) {
  const item = row?.reference_values?.[index]
  return String(item?.value || '-').trim() || '-'
}

function firstCompareReferenceValue(row) {
  const firstValue = row?.reference_values?.find((item) => item?.value && item.value !== '-')?.value
  if (firstValue) return String(firstValue).trim()
  return simplifyReferenceValue(row?.reference_summary || row?.reference_value)
}

function simplifyReferenceValue(value) {
  const text = String(value || '').trim()
  if (!text || text === '-') return ''
  const noMajority = text.replace(/（众数[^）]*）/g, '').trim()
  const firstVariant = noMajority.split('；')[0] || noMajority
  return firstVariant.trim()
}

function commonPrefixLength(left, right) {
  const maxLength = Math.min(left.length, right.length)
  let index = 0
  while (index < maxLength && left[index] === right[index]) {
    index += 1
  }
  return index
}

function commonSuffixLength(left, right, prefixLength = 0) {
  const maxLength = Math.min(left.length, right.length) - prefixLength
  let count = 0
  while (
    count < maxLength &&
    left[left.length - 1 - count] === right[right.length - 1 - count]
  ) {
    count += 1
  }
  return count
}

function renderDiffText(text, prefixLength, suffixLength) {
  if (!text) {
    return '<span class="compare-empty">-</span>'
  }
  const safePrefix = Math.min(prefixLength, text.length)
  const maxSuffix = Math.max(0, text.length - safePrefix)
  const safeSuffix = Math.min(suffixLength, maxSuffix)
  const diffStart = safePrefix
  const diffEnd = text.length - safeSuffix
  const before = text.slice(0, diffStart)
  const changed = text.slice(diffStart, diffEnd)
  const after = text.slice(diffEnd)
  if (!changed && before === text) {
    return escapeHtml(text)
  }
  return `${escapeHtml(before)}${changed ? `<span class="compare-diff-mark">${escapeHtml(changed)}</span>` : ''}${escapeHtml(after)}`
}

function highlightOriginalText(context, originalText) {
  if (!context && !originalText) return '-'
  
  const text = context || originalText || ''
  const escapedText = escapeHtml(text)
  
  if (!originalText) {
    return escapedText
  }
  
  const exactRegex = new RegExp(`(${escapeRegExp(originalText)})`, 'gi')
  if (exactRegex.test(text)) {
    return highlightMatches(text, exactRegex)
  }

  const compactOriginal = String(originalText).replace(/\s+/g, '')
  if (compactOriginal.length > 1 && compactOriginal.length <= 80) {
    const flexiblePattern = compactOriginal.split('').map(escapeRegExp).join('\\s*')
    const flexibleRegex = new RegExp(`(${flexiblePattern})`, 'gi')
    if (flexibleRegex.test(text)) {
      return highlightMatches(text, flexibleRegex)
    }
  }

  return escapedText
}

function escapeRegExp(text) {
  return String(text).replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

function highlightMatches(text, regex) {
  regex.lastIndex = 0
  let result = ''
  let lastIndex = 0
  for (const match of String(text).matchAll(regex)) {
    const matchText = match[0]
    const matchIndex = match.index ?? 0
    result += escapeHtml(String(text).slice(lastIndex, matchIndex))
    result += `<span class="highlight-problem">${escapeHtml(matchText)}</span>`
    lastIndex = matchIndex + matchText.length
  }
  result += escapeHtml(String(text).slice(lastIndex))
  return result
}

function escapeHtml(text) {
  return String(text)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

onUnmounted(() => {
  stopReviewsPolling()
  stopSnippetProgressPolling()
  releaseIssuePdfSource()
})
</script>

<style>
.review-container {
  padding: 20px;
}

.review-subtabs {
  margin-top: -4px;
}

.page-title {
  margin-bottom: 20px;
  color: #333;
  font-size: 20px;
  font-weight: 600;
}

.upload-section,
.table-section,
.issues-section,
.report-section {
  background: #fff;
  border-radius: 8px;
  padding: 20px;
  margin-bottom: 20px;
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.04);
}

.upload-tip {
  color: #909399;
  font-size: 12px;
  margin-top: 6px;
}

.review-mode-toolbar {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-top: 16px;
  flex-wrap: wrap;
}

.review-mode-label {
  font-size: 14px;
  color: #334155;
  font-weight: 600;
}

.review-mode-hint {
  font-size: 13px;
  color: #64748b;
}

.ai-model-toolbar {
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px dashed #e2e8f0;
}

.compare-audit-section {
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.snippet-audit-section {
  padding-top: 8px;
}

.snippet-editor-card {
  border: 1px solid #dbe4f0;
  border-radius: 16px;
  padding: 24px 24px 20px;
  background:
    linear-gradient(180deg, rgba(255,255,255,0.96), #f7fafc 140px),
    repeating-linear-gradient(-12deg, rgba(47,118,201,0.04) 0 12px, transparent 12px 24px);
}

.snippet-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 18px;
}

.snippet-progress {
  margin-top: 16px;
}

.snippet-result {
  margin-top: 16px;
  padding: 10px 12px;
  border-radius: 8px;
  background: #f0f9eb;
  color: #3d6b1f;
  font-size: 14px;
}

.snippet-result.is-error {
  background: #fef0f0;
  color: #b42318;
}

.snippet-preview {
  margin-top: 16px;
}

.snippet-preview-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
  font-size: 14px;
  color: #303133;
}

.snippet-preview-count {
  color: #909399;
  font-size: 13px;
}

.snippet-preview-empty,
.snippet-preview-more {
  margin-top: 8px;
  font-size: 13px;
  color: #909399;
}

.issue-flag-row {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 6px;
}

.observation-item + .observation-item {
  margin-top: 10px;
}

.observation-title {
  font-weight: 600;
  color: #1f2937;
}

.observation-desc {
  margin-top: 4px;
  color: #4b5563;
  line-height: 1.6;
}

.cluster-hint {
  margin-top: 6px;
  color: #6b7280;
  font-size: 12px;
  line-height: 1.5;
}

.compare-upload-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
}

.compare-upload-card {
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  padding: 16px;
  background: #f8fafc;
}

.compare-upload-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 12px;
}

.compare-upload-title {
  font-size: 14px;
  font-weight: 600;
  color: #0f172a;
}

.compare-upload-clear {
  padding: 0;
  height: auto;
  font-size: 13px;
}

/* 对比审核：文件行的删除按钮常显，避免必须悬停文件行才出现 */
.compare-upload-card .el-upload-list__item .el-icon--close {
  display: inline-flex;
}

.compare-mode-toolbar {
  margin-top: 0;
}

.compare-action-row {
  display: flex;
  justify-content: flex-start;
}

.compare-result-section {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.compare-result-title {
  display: flex;
  align-items: center;
  gap: 8px;
}

.compare-lang-label {
  margin-left: 8px;
  font-size: 12px;
  font-weight: 500;
  color: #64748b;
}

.compare-result-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
  flex-wrap: wrap;
}

.compare-result-toolbar-text {
  font-size: 13px;
  color: #475569;
}

.compare-summary-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
}

.compare-summary-card {
  padding: 14px;
  border-radius: 10px;
  border: 1px solid #e2e8f0;
  background: #f8fafc;
}

.compare-summary-name {
  margin-top: 8px;
  font-size: 14px;
  font-weight: 600;
  color: #0f172a;
  word-break: break-word;
}

.compare-result-block h4 {
  margin: 0 0 10px;
  font-size: 14px;
  color: #334155;
}

.compare-table-wrap {
  width: 100%;
  max-width: 100%;
  overflow-x: auto;
  overflow-y: hidden;
  border: 1px solid #e5e7eb;
  border-radius: 10px;
  background: #fff;
}

.compare-table-wrap :deep(.el-table) {
  min-width: max-content;
}

.compare-table-wrap :deep(.el-table__header-wrapper),
.compare-table-wrap :deep(.el-table__body-wrapper),
.compare-table-wrap :deep(.el-scrollbar__wrap) {
  overflow-x: visible !important;
}

.compare-table-wrap :deep(.el-table__fixed),
.compare-table-wrap :deep(.el-table__fixed-right) {
  box-shadow: none;
}

.compare-table-wrap :deep(.el-table__fixed-right::before),
.compare-table-wrap :deep(.el-table__fixed::before) {
  background-color: #dbe4ee;
}

.compare-diff-table :deep(.el-table__inner-wrapper::before) {
  display: none;
}

.compare-conclusion-cell {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  line-height: 1.6;
}

.compare-main-value {
  color: #1f2937;
}

.compare-view-switch {
  margin-left: auto;
}

/* 中英句对并排对照（参考平台对比模块的双栏布局） */
.bilingual-side-by-side {
  border: 1px solid #dcdfe6;
  border-radius: 6px;
  overflow: hidden;
  background: #fff;
  margin-bottom: 16px;
}

.bl-head,
.bl-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
}

.bl-head {
  background: #f5f7fa;
  font-weight: 500;
  font-size: 13px;
  color: #303133;
  border-bottom: 1px solid #dcdfe6;
}

.bl-head .bl-col {
  padding: 10px 14px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.bl-head .bl-col + .bl-col {
  border-left: 1px solid #dcdfe6;
}

.bl-body {
  max-height: 620px;
  overflow-y: auto;
}

.bl-row {
  border-bottom: 1px solid #ebeef5;
  font-size: 13px;
  line-height: 1.7;
}

.bl-row:last-child {
  border-bottom: none;
}

.bl-row.bl-diff {
  background: #fef0f0;
}

.bl-cell {
  display: flex;
  gap: 10px;
  padding: 8px 14px;
  word-break: break-word;
}

.bl-cell + .bl-cell {
  border-left: 1px solid #ebeef5;
}

.bl-row.bl-diff .bl-cell + .bl-cell {
  border-left-color: #fbc4c4;
}

.bl-line {
  flex: 0 0 42px;
  color: #909399;
  font-variant-numeric: tabular-nums;
  text-align: right;
}

.bl-row.bl-diff .bl-line {
  color: #f56c6c;
}

.bl-text {
  flex: 1;
  color: #303133;
}

.bl-status {
  padding: 8px 14px;
  background: #f5f7fa;
  border-top: 1px solid #dcdfe6;
  font-size: 12px;
  color: #606266;
}

.progress-section {
  margin-top: 15px;
  width: 260px;
}

.progress-text {
  display: block;
  text-align: left;
  margin-top: 8px;
  font-size: 12px;
  color: #606266;
}

.table-section h3,
.issues-section h3,
.report-section h3 {
  margin-bottom: 15px;
  color: #333;
  font-size: 16px;
  font-weight: 600;
}

.table-header-actions {
  display: flex;
  gap: 12px;
  margin-bottom: 12px;
  flex-wrap: wrap;
}

.upload-btn {
  display: inline-block;
}

.filter-section {
  display: flex;
  gap: 12px;
  margin-bottom: 15px;
  flex-wrap: wrap;
}

.filter-input {
  width: 200px;
}

.filter-select {
  width: 150px;
}

.issue-stats {
  margin-bottom: 15px;
}

.stat-badge {
  display: inline-block;
  padding: 5px 12px;
  border-radius: 20px;
  margin-right: 10px;
  font-size: 14px;
}

.stat-fatal { background: #fef0f0; color: #dc3545; }
.stat-serious { background: #fff7ed; color: #fd7e14; }
.stat-general { background: #fffbeb; color: #ffc107; }
.stat-suggestion { background: #ecfdf5; color: #10b981; }

.context-text {
  font-size: 12px;
  color: #606266;
  line-height: 1.6;
  word-break: break-all;
}

.suggestion-wrap {
  display: block;
  white-space: normal;
  word-break: break-word;
  overflow-wrap: anywhere;
  line-height: 1.5;
}

.issue-detail-table :deep(.el-table__cell) {
  vertical-align: top;
}

.issue-detail-table :deep(.suggestion-column .cell) {
  overflow: visible;
  white-space: normal;
}

.suggestion-overview {
  color: #101828;
  font-size: 13px;
  font-weight: 600;
  line-height: 1.6;
}

.suggestion-detail {
  margin-top: 6px;
  color: #4b5563;
  font-size: 13px;
  font-weight: 400;
  line-height: 1.6;
  white-space: pre-wrap;
}

.issue-rule-id {
  margin-top: 4px;
  font-size: 11px;
  color: #909399;
  word-break: break-all;
}

.table-section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
}

.table-section-head h3 {
  margin: 0;
}

.history-toolbar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 12px;
}

.history-toolbar-hint {
  font-size: 12px;
  color: #909399;
}

.suggestion-diff {
  margin-top: 6px;
  padding: 8px 10px;
  border-radius: 8px;
  background: #fcfcfd;
  border: 1px solid #eaecf0;
  font-size: 12px;
  color: #4b5563;
}

.suggestion-diff-row {
  display: flex;
  gap: 8px;
  align-items: flex-start;
}

.suggestion-diff-row + .suggestion-diff-row {
  margin-top: 4px;
}

.suggestion-diff-label {
  flex: 0 0 30px;
  color: #6b7280;
}

.diff-remove {
  color: #b42318;
  background: #fef3f2;
  border-radius: 4px;
  padding: 0 2px;
  text-decoration: line-through;
}

.diff-add {
  color: #b42318;
  background: #fff1f3;
  border-radius: 4px;
  padding: 0 2px;
  font-weight: 600;
}

.issue-action-cell {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.issue-inline-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}

.provider-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 3px;
  align-items: center;
}

.provider-tag-item {
  font-size: 10px !important;
  padding: 0 5px !important;
  height: 18px !important;
  line-height: 18px !important;
}

.report-content {
  border: 1px solid #ebeef5;
  border-radius: 6px;
  padding: 16px;
  background: #fafafa;
}

.report-header {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 8px;
  margin-bottom: 16px;
  padding-bottom: 16px;
  border-bottom: 1px solid #ebeef5;
  line-height: 1.8;
}

.report-summary {
  margin-bottom: 16px;
}

.report-summary h4,
.report-issues h4 {
  margin-bottom: 10px;
  color: #333;
  font-size: 14px;
  font-weight: 600;
}

.report-summary p {
  color: #606266;
  line-height: 1.7;
}

.report-actions {
  margin-top: 20px;
  text-align: right;
}

.stats-row {
  display: flex;
  gap: 15px;
  flex-wrap: wrap;
}

.stat-item {
  padding: 6px 14px;
  border-radius: 18px;
  font-size: 14px;
}

.stat-item.fatal { background: #fef0f0; color: #dc3545; }
.stat-item.serious { background: #fff7ed; color: #fd7e14; }
.stat-item.general { background: #fffbeb; color: #ffc107; }
.stat-item.suggestion { background: #ecfdf5; color: #10b981; }

/* 行内报告样式 */
.inline-report {
  padding: 16px 24px;
  background: #fafafa;
  border-left: 3px solid #409eff;
}

.inline-report .report-meta {
  display: flex;
  gap: 24px;
  flex-wrap: wrap;
  padding: 12px 16px;
  background: #fff;
  border-radius: 6px;
  margin-bottom: 12px;
  font-size: 13px;
  color: #606266;
}

.inline-report .meta-item {
  display: inline-block;
}

.inline-report .report-content {
  background: #fff;
  border-radius: 6px;
  padding: 16px;
}

.inline-report .loading-report {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 24px;
  color: #909399;
  font-size: 14px;
}

.inline-report .empty-report {
  padding: 24px;
}

.inline-report .issue-detail {
  line-height: 1.7;
}

.inline-report .issue-detail .suggestion-text,
.inline-report .issue-detail .basis-text {
  margin-top: 6px;
  font-size: 13px;
  color: #606266;
}

.inline-report .issue-detail .suggestion-text strong,
.inline-report .issue-detail .basis-text strong {
  color: #409eff;
}

.inline-report .issue-detail .context-text {
  font-size: 13px;
  color: #606266;
  word-break: break-word;
}

.inline-report .filter-section {
  margin: 12px 0;
}

/* 问题详情弹窗样式 */
.issue-dialog-toolbar {
  display: flex;
  align-items: center;
  margin-bottom: 12px;
  flex-wrap: wrap;
  gap: 8px;
}
.issue-view-tabs {
  margin-bottom: 10px;
}
.issue-detail-layout {
  display: flex;
  gap: 14px;
  align-items: stretch;
  min-width: 0;
}
.issue-detail-list {
  flex: 1 1 100%;
  min-width: 0;
}
.issue-detail-layout.with-pdf .issue-detail-list {
  flex: 1 1 56%;
  max-width: 56%;
}
.issue-detail-pdf {
  flex: 1 1 44%;
  min-width: 0;
  display: flex;
  flex-direction: column;
  border: 1px solid #e4e7ed;
  border-radius: 6px;
  overflow: hidden;
  background: #fff;
}
.issue-pdf-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 12px;
  border-bottom: 1px solid #e4e7ed;
  background: #f5f7fa;
}
.issue-pdf-title {
  font-size: 13px;
  font-weight: 600;
  color: #303133;
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.issue-pdf-hint {
  font-size: 12px;
  color: #909399;
  white-space: nowrap;
}
.issue-pdf-frame {
  height: 60vh;
  min-height: 360px;
  display: flex;
  align-items: center;
  justify-content: center;
}
.issue-pdf-frame :deep(.pdf-preview) {
  width: 100%;
  height: 100%;
  border-radius: 0;
}
.issue-detail-table :deep(.issue-row-focused) > td {
  background: #ecf5ff !important;
}
.locate-muted {
  font-size: 12px;
  color: #a8abb2;
}
@media (max-width: 1100px) {
  .issue-detail-layout {
    flex-direction: column;
  }
  .issue-detail-layout.with-pdf .issue-detail-list {
    flex: 1 1 auto;
    max-width: 100%;
  }
  .issue-detail-pdf {
    width: 100%;
  }
  .issue-pdf-frame {
    height: 52vh;
  }
}
.hold-category-summary {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 12px;
}
.audit-trace-panel {
  margin-bottom: 16px;
}
.audit-trace-panel .el-card__header {
  padding: 10px 16px;
  background: #f5f7fa;
}
.trace-panel-header {
  display: flex;
  align-items: center;
  gap: 8px;
  font-weight: 500;
}
.trace-badge {
  margin-left: 4px;
}
.dialog-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-top: 12px;
  padding: 8px 0;
  color: #606266;
  flex-wrap: wrap;
  gap: 8px;
}
.table-pagination {
  display: flex;
  justify-content: flex-end;
  margin-top: 12px;
}
.task-progress-text {
  margin-top: 6px;
  font-size: 12px;
  line-height: 1.5;
  color: #606266;
}
.text-error { color: #f56c6c; font-family: 'Courier New', monospace; font-size: 13px; }
.text-success { color: #67c23a; font-size: 13px; }

/* 审核覆盖率面板 */
.coverage-card {
  margin-bottom: 12px;
}
.coverage-card .card-header {
  display: flex;
  align-items: center;
  gap: 8px;
}
.coverage-summary {
  display: flex;
  gap: 24px;
  flex-wrap: wrap;
}
.coverage-item {
  display: flex;
  flex-direction: column;
  align-items: center;
  min-width: 100px;
}
.coverage-label {
  font-size: 12px;
  color: #909399;
}
.coverage-value {
  font-size: 18px;
  font-weight: 600;
  color: #303133;
}
.coverage-detail {
  margin-top: 16px;
  border-top: 1px solid #EBEEF5;
  padding-top: 12px;
}
.coverage-section {
  margin-bottom: 16px;
}
.coverage-section h4 {
  font-size: 13px;
  color: #606266;
  margin: 0 0 8px 0;
  padding-bottom: 4px;
  border-bottom: 1px solid #F2F3F5;
}
.severity-bars {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.severity-bar-row {
  display: flex;
  align-items: center;
}
.severity-bar-label {
  width: 48px;
  font-size: 12px;
  color: #606266;
  text-align: right;
}

.context-cell {
  font-size: 13px;
  line-height: 1.6;
  word-break: break-all;
  color: #303133;
}

.issue-original-main {
  color: #1f2937;
}

.issue-original-snippet {
  margin-top: 6px;
  color: #909399;
  font-size: 12px;
  line-height: 1.6;
}

.compare-context-block {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.compare-context-row {
  display: grid;
  grid-template-columns: 64px minmax(0, 1fr);
  gap: 10px;
  align-items: start;
  padding: 8px 10px;
  border: 1px solid #e5e7eb;
  border-radius: 8px;
}

.compare-context-row.reference {
  border-color: #fecaca;
}

.compare-context-label {
  padding-top: 1px;
  font-size: 12px;
  font-weight: 700;
  line-height: 1.7;
  color: #475569;
}

.compare-context-row.reference .compare-context-label {
  color: #b42318;
}

.compare-context-value {
  font-size: 13px;
  line-height: 1.7;
  color: #1f2937;
  word-break: break-word;
  white-space: pre-wrap;
}

.compare-diff-mark {
  display: inline;
  color: #b42318;
  font-weight: 700;
}

.compare-empty {
  color: #98a2b3;
  font-style: italic;
}

.highlight-problem {
  color: #1f2937;
  font-weight: 500;
  background-color: #fff4cc;
  padding: 1px 4px;
  border-radius: 3px;
  border: 1px solid #f5e0a3;
}

.gold-upload {
  display: inline-flex;
  vertical-align: middle;
}

.parsed-text-meta {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}

.gold-summary-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(120px, 1fr));
  gap: 12px;
}

.gold-summary-card {
  padding: 12px 14px;
  border-radius: 8px;
  background: #f5f7fa;
  border: 1px solid #ebeef5;
}

.gold-label {
  font-size: 12px;
  color: #909399;
}

.gold-value {
  margin-top: 6px;
  font-size: 22px;
  font-weight: 700;
  color: #303133;
}

.gold-tabs {
  margin-top: 12px;
}

@media (max-width: 900px) {
  .compare-upload-grid,
  .compare-summary-grid,
  .gold-summary-grid {
    grid-template-columns: repeat(2, minmax(120px, 1fr));
  }

  .compare-result-toolbar {
    align-items: flex-start;
    flex-direction: column;
  }
}

@media (max-width: 640px) {
  .compare-upload-grid,
  .compare-summary-grid,
  .gold-summary-grid,
  .report-header {
    grid-template-columns: 1fr;
  }
}

/* 术语匹配率分析面板 */
.terminology-card {
  margin-bottom: 12px;
}
.match-distribution {
  margin-bottom: 4px;
}
.dist-title {
  font-size: 13px;
  font-weight: 600;
  color: #606266;
  margin-bottom: 8px;
}
.dist-bars {
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.dist-bar {
  display: flex;
  align-items: center;
  gap: 8px;
}
.dist-label {
  width: 90px;
  font-size: 11px;
  color: #606266;
  text-align: right;
  flex-shrink: 0;
}
.dist-track {
  flex: 1;
  height: 14px;
  background: #f0f0f0;
  border-radius: 7px;
  overflow: hidden;
}
.dist-fill {
  height: 100%;
  border-radius: 7px;
  transition: width 0.4s ease;
}
.dist-count {
  width: 65px;
  font-size: 12px;
  text-align: left;
  flex-shrink: 0;
}
.term-stat-item {
  display: flex;
  flex-direction: column;
  align-items: center;
  min-width: 80px;
}
.term-stat-label {
  font-size: 11px;
  color: #909399;
}
.term-stat-value {
  font-size: 20px;
  font-weight: 600;
  color: #303133;
}
</style>
