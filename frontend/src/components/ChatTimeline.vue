<script setup lang="ts">
	import { nextTick, onMounted, ref, watch } from 'vue';
	import {
		BookOpenCheck,
		Clock,
		FileSpreadsheet,
		Loader2,
		RefreshCw,
		RotateCcw,
		Send,
		Sparkles,
		Square,
	} from 'lucide-vue-next';
	import type {
		ChatMessage,
		ReferenceMetadata,
		SampleQuestionItem,
	} from '../types';
	import {
		formatItemTypeLabel,
		formatPageSpan,
		renderMarkdownWithMathAndRefs,
	} from '../utils/markdownRenderer';

	const props = defineProps<{
		messages: ChatMessage[];
		isGenerating: boolean;
		referencesMap: Record<number, ReferenceMetadata>;
		activeRefId: number | null;
	}>();

	const emit = defineEmits<{
		(e: 'send', query: string): void;
		(e: 'stop'): void;
		(e: 'clear'): void;
		(e: 'select-ref', refMeta: ReferenceMetadata): void;
	}>();

	const inputQuery = ref('');
	const scrollContainer = ref<HTMLElement | null>(null);

	const fallbackQuestions: SampleQuestionItem[] = [
		{
			id: -1,
			meeting_id: 0,
			meeting_title: '資訊與影音／電氣商品一致性研討會',
			meeting_date: null,
			question:
				'請依時間順序整理歷年一致性研討會關於 RoHS 限用物質含有情況標示與證書換發的宣導事項與相關決議演變？',
		},
		{
			id: -2,
			meeting_id: 0,
			meeting_title: '太陽光電模組檢測技術一致性研討會',
			meeting_date: null,
			question:
				'請依時間順序整理太陽光電模組一致性研討會關於利基應用型模組 VPC 證書加註，以及靜態機械負載 5400Pa 的演變？',
		},
		{
			id: -3,
			meeting_id: 0,
			meeting_title: '儲能系統 SAT 測項一致性會議',
			meeting_date: '2023-04-10',
			question:
				'儲能系統 SAT 測試中，8.2.1.4 介電電壓的施打電壓計算公式、跳脫電流與施打位置規定為何？',
		},
	];

	const sampleQuestions = ref<SampleQuestionItem[]>([]);
	const isLoadingSamples = ref(false);

	async function loadRandomSampleQuestions(excludeCurrent = false) {
		isLoadingSamples.value = true;
		try {
			const params = new URLSearchParams({ limit: '4' });
			if (excludeCurrent && sampleQuestions.value.length > 0) {
				const currentIds = sampleQuestions.value
					.map((q) => q.id)
					.filter((id) => id > 0);
				if (currentIds.length > 0) {
					params.set('exclude', currentIds.join(','));
				}
			}
			const resp = await fetch(
				`/api/sample-questions?${params.toString()}`,
			);
			if (!resp.ok) {
				throw new Error(`HTTP ${resp.status}`);
			}
			const rows = (await resp.json()) as SampleQuestionItem[];
			sampleQuestions.value = rows.length > 0 ? rows : fallbackQuestions;
		} catch {
			if (sampleQuestions.value.length === 0) {
				sampleQuestions.value = fallbackQuestions;
			}
		} finally {
			isLoadingSamples.value = false;
		}
	}

	function renderMessageHtml(rawMarkdown: string): string {
		return renderMarkdownWithMathAndRefs(rawMarkdown, props.referencesMap);
	}

	function handleMarkdownClick(event: MouseEvent) {
		const target = event.target as HTMLElement | null;
		if (!target) return;
		const btn = target.closest<HTMLButtonElement>(
			'button.ref-pill[data-ref-id]',
		);
		if (!btn) return;

		const idStr = btn.dataset.refId;
		if (!idStr) return;
		const refId = Number.parseInt(idStr, 10);
		const meta = props.referencesMap[refId];
		if (meta) {
			emit('select-ref', meta);
		}
	}

	function submitForm() {
		const q = inputQuery.value.trim();
		if (!q || props.isGenerating) return;
		inputQuery.value = '';
		emit('send', q);
	}

	function handleKeydown(event: KeyboardEvent) {
		if (event.key === 'Enter' && !event.shiftKey) {
			event.preventDefault();
			submitForm();
		}
	}

	function askSuggested(question: string) {
		if (props.isGenerating) return;
		emit('send', question);
	}

	onMounted(() => {
		void loadRandomSampleQuestions(false);
	});

	watch(
		() =>
			props.messages
				.map(
					(m) =>
						`${m.content.length}-${m.citedReferences?.length ?? 0}`,
				)
				.join('|'),
		async () => {
			await nextTick();
			if (scrollContainer.value) {
				scrollContainer.value.scrollTop =
					scrollContainer.value.scrollHeight;
			}
		},
	);
</script>

<template>
	<div class="flex h-full flex-col bg-slate-50">
		<!-- 對話與時間軸捲動區 -->
		<div ref="scrollContainer" class="flex-1 overflow-y-auto px-4 py-6 sm:px-8">
			<!-- 初始引導畫面 -->
			<div v-if="messages.length === 0"
				class="mx-auto flex max-w-2xl flex-col items-center justify-center py-10 text-center">
				<div
					class="mb-4 flex h-14 w-14 items-center justify-center rounded-2xl bg-indigo-600 text-white shadow-md shadow-indigo-200">
					<BookOpenCheck class="h-7 w-7" />
				</div>
				<h2 class="text-xl font-bold tracking-tight text-slate-900">
					一致性會議紀錄跨年度沿革查詢（議題與宣導事項）
				</h2>
				<p class="mt-2 max-w-xl text-sm leading-relaxed text-slate-600">
					系統採用混合檢索（BGE-M3 向量 ＋ 正體中文 Trigram 關鍵字 RRF
					融合），強制依會議年份由舊到新梳理「討論議題決議」與「宣導事項」演變。點擊回答內引用膠囊或左側歷次會議列表，即可於右側直接檢視原始
					PDF。
				</p>

				<div class="mt-8 w-full space-y-2.5 text-left">
					<div class="flex items-center justify-between">
						<div
							class="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-slate-500">
							<Sparkles class="h-3.5 w-3.5 text-indigo-500" />
							<span>業者實務範例查詢題目</span>
						</div>
						<button type="button" :disabled="isLoadingSamples"
							class="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-slate-600 transition hover:border-indigo-300 hover:text-indigo-700 disabled:opacity-50 cursor-pointer"
							@click="loadRandomSampleQuestions(true)">
							<RefreshCw class="h-3 w-3" :class="isLoadingSamples ? 'animate-spin' : ''" />
							<span>換一批</span>
						</button>
					</div>

					<button v-for="sq in sampleQuestions" :key="sq.id" type="button"
						class="group flex w-full flex-col gap-1 rounded-xl border border-slate-200 bg-white px-4 py-3 text-left shadow-xs transition hover:border-indigo-300 hover:bg-indigo-50/50 cursor-pointer"
						@click="askSuggested(sq.question)">
						<span class="text-sm text-slate-800 group-hover:text-indigo-950">
							{{ sq.question }}
						</span>
						<span class="text-[11px] text-slate-400">
							衍生自：{{
								sq.meeting_date ? `${sq.meeting_date} · ` : ''
							}}{{ sq.meeting_title }}
						</span>
					</button>
				</div>
			</div>

			<!-- 訊息串流列表 -->
			<div v-else class="mx-auto max-w-3xl space-y-6">
				<div v-for="msg in messages" :key="msg.id" :class="msg.role === 'user'
						? 'flex justify-end'
						: 'flex justify-start'
					">
					<!-- 使用者提問泡泡 -->
					<div v-if="msg.role === 'user'"
						class="max-w-[85%] rounded-2xl rounded-tr-sm bg-indigo-600 px-4 py-3 text-sm leading-relaxed text-white shadow-xs">
						<p class="whitespace-pre-wrap">{{ msg.content }}</p>
					</div>

					<!-- AI 沿革彙整卡片 -->
					<div v-else class="w-full rounded-2xl border border-slate-200 bg-white p-5 shadow-xs">
						<div class="mb-3 flex items-center justify-between border-b border-slate-100 pb-2.5">
							<div class="flex items-center gap-2">
								<Clock class="h-4 w-4 text-indigo-600" />
								<span class="text-xs font-semibold text-slate-700">歷年會議紀錄沿革彙整（討論議題與宣導事項 ·
									由舊到新）</span>
							</div>
							<span v-if="msg.isStreaming"
								class="inline-flex items-center gap-1.5 rounded-full bg-indigo-50 px-2.5 py-0.5 text-xs font-medium text-indigo-700">
								<Loader2 class="h-3 w-3 animate-spin" />
								正在檢索並梳理沿革...
							</span>
						</div>

						<!-- 錯誤訊息 -->
						<div v-if="msg.error"
							class="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">
							{{ msg.error }}
						</div>

						<!-- 等待首個 Token -->
						<div v-else-if="!msg.content && msg.isStreaming"
							class="flex items-center gap-2 py-4 text-sm text-slate-500">
							<Loader2 class="h-4 w-4 animate-spin text-indigo-600" />
							<span>正在執行混合檢索與載入本地模型生成回答...</span>
						</div>

						<!-- 即時 Markdown + KaTeX 公式內文與可點擊 [REF:id] 膠囊 -->
						<div v-else class="markdown-body text-sm text-slate-800" @click="handleMarkdownClick"
							v-html="renderMessageHtml(msg.content)" />

						<!-- 第一層（主要展開區）：僅顯示回答內文實際有 [REF:id] 引用之來源文件（同檔案同頁已合併） -->
						<div v-if="
							msg.citedReferences &&
							msg.citedReferences.length > 0
						" class="mt-5 border-t border-slate-100 pt-3.5">
							<div class="mb-2 text-xs font-semibold text-slate-600">
								本回答引用的原始會議紀錄時間軸（點擊直接跳轉右側
								PDF 頁碼）：
							</div>
							<div class="flex flex-wrap gap-2">
								<button v-for="refItem in msg.citedReferences" :key="refItem.id" type="button"
									class="inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs transition cursor-pointer"
									:class="activeRefId === refItem.id
											? 'border-indigo-600 bg-indigo-600 text-white shadow-xs'
											: 'border-slate-200 bg-slate-50 text-slate-700 hover:border-indigo-300 hover:bg-indigo-50'
										" :title="refItem.topic" @click="emit('select-ref', refItem)">
									<span class="rounded-full px-1.5 py-0.5 text-[10px] font-bold" :class="activeRefId === refItem.id
											? 'bg-white/20 text-white'
											: refItem.item_type ===
												'announcement'
												? 'bg-teal-100 text-teal-800'
												: 'bg-indigo-100 text-indigo-800'
										">
										{{
											formatItemTypeLabel(
												refItem.item_type,
											)
										}}
									</span>
									<span class="font-mono text-[11px] opacity-80">
										{{
											refItem.meeting_date ?? '未載明日期'
										}}
									</span>
									<span class="font-semibold">
										{{
											refItem.meeting_title.length > 14
												? `${refItem.meeting_title.slice(0, 14)}…`
												: refItem.meeting_title
										}}
									</span>
									<span class="rounded bg-black/5 px-1.5 py-0.5 font-mono text-[11px]">
										{{ formatPageSpan(refItem) }}
									</span>
									<span v-if="refItem.has_media"
										class="inline-flex items-center gap-0.5 rounded-full bg-amber-100 px-1.5 py-0.5 text-[10px] font-bold text-amber-800">
										<FileSpreadsheet class="h-3 w-3" />
										含附圖/表
									</span>
								</button>
							</div>
						</div>
					</div>
				</div>
			</div>
		</div>

		<!-- 底部輸入列 -->
		<div class="border-t border-slate-200 bg-white px-4 py-3.5 sm:px-8">
			<div class="mx-auto flex max-w-3xl items-center gap-2.5">
				<button v-if="messages.length > 0" type="button" title="清除對話紀錄"
					class="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-slate-200 text-slate-500 transition hover:bg-slate-100 hover:text-slate-700 cursor-pointer"
					@click="emit('clear')">
					<RotateCcw class="h-4 w-4" />
				</button>

				<div class="relative flex-1">
					<textarea v-model="inputQuery" rows="2"
						placeholder="輸入檢測規範、CNS/IEC 標準編號或關鍵字，查詢歷年會議議題決議與宣導事項演變... (Enter 送出，Shift+Enter 換行)"
						class="w-full resize-none rounded-xl border border-slate-300 bg-slate-50 px-3.5 py-2.5 text-sm text-slate-900 placeholder:text-slate-400 focus:border-indigo-500 focus:bg-white focus:outline-none focus:ring-2 focus:ring-indigo-500/20"
						:disabled="isGenerating" @keydown="handleKeydown" />
				</div>

				<button v-if="isGenerating" type="button"
					class="inline-flex h-10 shrink-0 items-center gap-1.5 rounded-xl bg-rose-600 px-4 text-sm font-semibold text-white shadow-xs transition hover:bg-rose-700 cursor-pointer"
					@click="emit('stop')">
					<Square class="h-3.5 w-3.5 fill-current" />
					停止
				</button>
				<button v-else type="button" :disabled="!inputQuery.trim()"
					class="inline-flex h-10 shrink-0 items-center gap-1.5 rounded-xl bg-indigo-600 px-4 text-sm font-semibold text-white shadow-xs transition hover:bg-indigo-700 disabled:cursor-not-allowed disabled:opacity-45 cursor-pointer"
					@click="submitForm">
					<Send class="h-4 w-4" />
					查詢
				</button>
			</div>
		</div>
	</div>
</template>
