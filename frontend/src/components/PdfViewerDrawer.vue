<script setup lang="ts">
	import {
		computed,
		nextTick,
		onBeforeUnmount,
		ref,
		shallowRef,
		watch,
	} from 'vue';
	import * as pdfjsLib from 'pdfjs-dist';
	import type { TextItem } from 'pdfjs-dist/types/src/display/api';
	import pdfWorkerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url';
	import {
		ChevronDown,
		ChevronLeft,
		ChevronRight,
		ChevronUp,
		ExternalLink,
		FileSpreadsheet,
		Loader2,
		Search,
		X,
		ZoomIn,
		ZoomOut,
	} from 'lucide-vue-next';
	import type { PdfViewerTarget } from '../types';

	pdfjsLib.GlobalWorkerOptions.workerSrc = pdfWorkerUrl;

	const props = defineProps<{
		isOpen: boolean;
		target: PdfViewerTarget | null;
	}>();

	const emit = defineEmits<{
		(e: 'close'): void;
	}>();

	interface ExtractedPageCache {
		items: TextItem[];
		fullTextLower: string;
		charToItemPos: Array<{ itemIdx: number; charIdx: number }>;
	}

	interface PdfRect {
		x1: number;
		y1: number;
		x2: number;
		y2: number;
	}

	interface SearchMatch {
		pageNum: number;
		pdfRects: PdfRect[];
	}

	interface ViewportHighlightBox {
		key: string;
		left: number;
		top: number;
		width: number;
		height: number;
		isActive: boolean;
	}

	const canvasEl = ref<HTMLCanvasElement | null>(null);
	const viewerScrollContainer = ref<HTMLElement | null>(null);
	const currentViewportSize = ref({ width: 0, height: 0 });
	const currentViewportObj = shallowRef<pdfjsLib.PageViewport | null>(null);

	const pdfDoc = shallowRef<pdfjsLib.PDFDocumentProxy | null>(null);
	const loadedMeetingId = ref<number | null>(null);
	const totalPages = ref(0);
	const currentPage = ref(1);
	const scale = ref(1.2);
	const isLoadingDoc = ref(false);
	const isRenderingPage = ref(false);
	const loadError = ref<string | null>(null);

	// PDF 內嵌文字層關鍵字搜尋狀態
	const pdfSearchQuery = ref('');
	const isScanningText = ref(false);
	const hasEmbeddedTextLayer = ref(true);
	const searchMatches = ref<SearchMatch[]>([]);
	const activeMatchIdx = ref(-1);

	let activeRenderTask: pdfjsLib.RenderTask | null = null;
	let searchDebounceTimer: ReturnType<typeof setTimeout> | null = null;
	let searchRunId = 0;
	let cachedTextMeetingId: number | null = null;
	let cachedPagesText: Map<number, ExtractedPageCache> = new Map();

	const isReferenceMode = computed(() => props.target?.mode === 'reference');

	const itemTypeDisplay = computed(() => {
		const t = props.target?.item_type;
		if (t === 'announcement') return '宣導事項';
		if (t === 'mixed') return '討論議題／宣導事項';
		return '討論議題';
	});

	const isWithinProposalRange = computed(() => {
		if (!props.target || props.target.mode !== 'reference') return false;
		return (
			currentPage.value >= props.target.start_page &&
			currentPage.value <= props.target.end_page
		);
	});

	const proposalRangePages = computed(() => {
		if (!props.target || props.target.mode !== 'reference') return [];
		const pages: number[] = [];
		for (
			let p = props.target.start_page;
			p <= props.target.end_page;
			p += 1
		) {
			pages.push(p);
		}
		return pages;
	});

	const rawPdfUrl = computed(() =>
		props.target
			? `/api/files/${props.target.meeting_id}#page=${currentPage.value}`
			: '#',
	);

	function charVisualWeight(ch: string): number {
		return ch.charCodeAt(0) > 0x7f ? 2 : 1;
	}

	function computeSubstringPdfRect(
		item: TextItem,
		startChar: number,
		endChar: number,
	): PdfRect | null {
		const s = item.str;
		if (!s || endChar <= startChar) return null;

		const tx = Number(item.transform[4] ?? 0);
		const ty = Number(item.transform[5] ?? 0);
		const fontH =
			item.height > 0
				? item.height
				: Math.hypot(
						Number(item.transform[2] ?? 0),
						Number(item.transform[3] ?? 12),
					) || 12;
		const totalW = item.width > 0 ? item.width : s.length * fontH * 0.55;

		let totalWeight = 0;
		let beforeWeight = 0;
		let matchWeight = 0;
		for (let i = 0; i < s.length; i += 1) {
			const w = charVisualWeight(s[i] ?? ' ');
			totalWeight += w;
			if (i < startChar) beforeWeight += w;
			else if (i < endChar) matchWeight += w;
		}
		if (totalWeight <= 0) return null;

		const x1 = tx + (beforeWeight / totalWeight) * totalW;
		const x2 = tx + ((beforeWeight + matchWeight) / totalWeight) * totalW;
		const y1 = ty - fontH * 0.18;
		const y2 = ty + fontH * 0.92;
		return { x1, y1, x2, y2 };
	}

	const currentPageHighlightBoxes = computed<ViewportHighlightBox[]>(() => {
		const vp = currentViewportObj.value;
		if (!vp || searchMatches.value.length === 0) return [];

		const boxes: ViewportHighlightBox[] = [];
		searchMatches.value.forEach((match, mIdx) => {
			if (match.pageNum !== currentPage.value) return;
			const isActive = mIdx === activeMatchIdx.value;
			match.pdfRects.forEach((r, rIdx) => {
				const converted = vp.convertToViewportRectangle([
					r.x1,
					r.y1,
					r.x2,
					r.y2,
				]) as number[];
				const vx1 = converted[0] ?? 0;
				const vy1 = converted[1] ?? 0;
				const vx2 = converted[2] ?? 0;
				const vy2 = converted[3] ?? 0;
				boxes.push({
					key: `${mIdx}-${rIdx}`,
					left: Math.min(vx1, vx2),
					top: Math.min(vy1, vy2),
					width: Math.max(4, Math.abs(vx2 - vx1)),
					height: Math.max(8, Math.abs(vy2 - vy1)),
					isActive,
				});
			});
		});

		return boxes;
	});

	async function ensureDocumentTextIndexed(
		doc: pdfjsLib.PDFDocumentProxy,
		meetingId: number,
	) {
		if (
			cachedTextMeetingId === meetingId &&
			cachedPagesText.size === doc.numPages
		) {
			return;
		}

		cachedPagesText = new Map();
		let totalChars = 0;

		for (let p = 1; p <= doc.numPages; p += 1) {
			const page = await doc.getPage(p);
			const textContent = await page.getTextContent();
			const textItems: TextItem[] = [];
			const charToItemPos: Array<{ itemIdx: number; charIdx: number }> =
				[];
			let concat = '';

			for (const rawItem of textContent.items) {
				if ('str' in rawItem && rawItem.str.length > 0) {
					const itemIdx = textItems.length;
					textItems.push(rawItem);
					const lowerStr = rawItem.str.toLowerCase();
					// 若兩組字串長度一致（絕大多數中英數），逐字建立精準對應；否則對齊首字元
					if (lowerStr.length === rawItem.str.length) {
						for (let c = 0; c < lowerStr.length; c += 1) {
							charToItemPos.push({ itemIdx, charIdx: c });
						}
					} else {
						for (let c = 0; c < lowerStr.length; c += 1) {
							charToItemPos.push({
								itemIdx,
								charIdx: Math.min(c, rawItem.str.length - 1),
							});
						}
					}
					concat += lowerStr;
					totalChars += rawItem.str.trim().length;
				}
			}

			cachedPagesText.set(p, {
				items: textItems,
				fullTextLower: concat,
				charToItemPos,
			});
		}

		cachedTextMeetingId = meetingId;
		hasEmbeddedTextLayer.value = totalChars > 0;
	}

	async function scrollActiveHighlightIntoView() {
		await nextTick();
		const container = viewerScrollContainer.value;
		if (!container) return;
		const activeEl = container.querySelector<HTMLElement>(
			"[data-active-pdf-match='true']",
		);
		if (activeEl) {
			activeEl.scrollIntoView({
				block: 'center',
				inline: 'nearest',
				behavior: 'smooth',
			});
		}
	}

	async function runPdfKeywordSearch(rawQuery: string) {
		const q = rawQuery.trim().toLowerCase();
		const doc = pdfDoc.value;
		const mId = loadedMeetingId.value;
		const myRun = ++searchRunId;

		if (!q || !doc || mId === null) {
			searchMatches.value = [];
			activeMatchIdx.value = -1;
			isScanningText.value = false;
			return;
		}

		isScanningText.value = true;
		try {
			await ensureDocumentTextIndexed(doc, mId);
			if (myRun !== searchRunId) return;

			if (!hasEmbeddedTextLayer.value) {
				searchMatches.value = [];
				activeMatchIdx.value = -1;
				return;
			}

			const found: SearchMatch[] = [];
			for (let p = 1; p <= doc.numPages; p += 1) {
				const pageCache = cachedPagesText.get(p);
				if (!pageCache || !pageCache.fullTextLower) continue;

				let fromIdx = 0;
				while (fromIdx <= pageCache.fullTextLower.length - q.length) {
					const hitStart = pageCache.fullTextLower.indexOf(
						q,
						fromIdx,
					);
					if (hitStart === -1) break;
					const hitEnd = hitStart + q.length;

					// 依跨或單一 TextItem 切出對應之 PDF 座標矩形
					const perItemSlices = new Map<
						number,
						{ minChar: number; maxChar: number }
					>();
					for (let k = hitStart; k < hitEnd; k += 1) {
						const mapping = pageCache.charToItemPos[k];
						if (!mapping) continue;
						const prev = perItemSlices.get(mapping.itemIdx);
						if (!prev) {
							perItemSlices.set(mapping.itemIdx, {
								minChar: mapping.charIdx,
								maxChar: mapping.charIdx + 1,
							});
						} else {
							prev.minChar = Math.min(
								prev.minChar,
								mapping.charIdx,
							);
							prev.maxChar = Math.max(
								prev.maxChar,
								mapping.charIdx + 1,
							);
						}
					}

					const rects: PdfRect[] = [];
					for (const [itemIdx, span] of perItemSlices.entries()) {
						const item = pageCache.items[itemIdx];
						if (item) {
							const rect = computeSubstringPdfRect(
								item,
								span.minChar,
								span.maxChar,
							);
							if (rect) rects.push(rect);
						}
					}

					if (rects.length > 0) {
						found.push({ pageNum: p, pdfRects: rects });
					}
					fromIdx = hitStart + Math.max(1, q.length);
				}
			}

			searchMatches.value = found;
			if (found.length > 0) {
				// 優先跳至目前所在頁或之後的第一筆命中，若無則回到第 1 筆命中
				const idxOnOrAfterCurrent = found.findIndex(
					(m) => m.pageNum >= currentPage.value,
				);
				const nextIdx =
					idxOnOrAfterCurrent !== -1 ? idxOnOrAfterCurrent : 0;
				activeMatchIdx.value = nextIdx;
				const targetPage = found[nextIdx]!.pageNum;
				if (targetPage !== currentPage.value) {
					currentPage.value = targetPage;
					await renderPage(targetPage, false);
				}
				await scrollActiveHighlightIntoView();
			} else {
				activeMatchIdx.value = -1;
			}
		} finally {
			if (myRun === searchRunId) {
				isScanningText.value = false;
			}
		}
	}

	async function stepSearchMatch(delta: number) {
		const total = searchMatches.value.length;
		if (total === 0) return;
		const nextIdx =
			(((activeMatchIdx.value + delta) % total) + total) % total;
		activeMatchIdx.value = nextIdx;
		const targetMatch = searchMatches.value[nextIdx];
		if (!targetMatch) return;

		if (targetMatch.pageNum !== currentPage.value) {
			currentPage.value = targetMatch.pageNum;
			await renderPage(targetMatch.pageNum, false);
		}
		await scrollActiveHighlightIntoView();
	}

	function handleSearchKeydown(event: KeyboardEvent) {
		if (event.key === 'Enter') {
			event.preventDefault();
			void stepSearchMatch(event.shiftKey ? -1 : 1);
		}
	}

	function clearPdfSearch() {
		pdfSearchQuery.value = '';
		searchMatches.value = [];
		activeMatchIdx.value = -1;
	}

	async function renderPage(pageNum: number, resetScroll = true) {
		const doc = pdfDoc.value;
		const canvas = canvasEl.value;
		if (!doc || !canvas) return;

		if (activeRenderTask) {
			activeRenderTask.cancel();
			activeRenderTask = null;
		}

		isRenderingPage.value = true;
		try {
			const page = await doc.getPage(pageNum);
			const dpr = window.devicePixelRatio || 1;
			const viewport = page.getViewport({ scale: scale.value });
			const outputViewport = page.getViewport({
				scale: scale.value * dpr,
			});

			currentViewportObj.value = viewport;
			currentViewportSize.value = {
				width: Math.floor(viewport.width),
				height: Math.floor(viewport.height),
			};

			const ctx = canvas.getContext('2d');
			if (!ctx) return;

			canvas.width = Math.floor(outputViewport.width);
			canvas.height = Math.floor(outputViewport.height);
			canvas.style.width = `${Math.floor(viewport.width)}px`;
			canvas.style.height = `${Math.floor(viewport.height)}px`;

			const renderTask = page.render({
				canvasContext: ctx,
				viewport: outputViewport,
			});
			activeRenderTask = renderTask;
			await renderTask.promise;

			if (resetScroll && viewerScrollContainer.value) {
				viewerScrollContainer.value.scrollTop = 0;
			}
		} catch (err: unknown) {
			if (
				err &&
				typeof err === 'object' &&
				'name' in err &&
				err.name === 'RenderingCancelledException'
			) {
				return;
			}
			console.error('渲染 PDF 頁面失敗:', err);
			loadError.value =
				err instanceof Error ? err.message : '渲染 PDF 頁面失敗';
		} finally {
			isRenderingPage.value = false;
		}
	}

	async function loadAndJumpToTarget(target: PdfViewerTarget) {
		loadError.value = null;

		if (pdfDoc.value && loadedMeetingId.value === target.meeting_id) {
			const pageNum = Math.min(
				Math.max(1, target.start_page),
				totalPages.value,
			);
			currentPage.value = pageNum;
			await renderPage(pageNum);
			return;
		}

		if (pdfDoc.value) {
			await pdfDoc.value.destroy();
			pdfDoc.value = null;
		}

		// 切換不同會議 PDF 時重置頁內搜尋結果與快取指標
		searchMatches.value = [];
		activeMatchIdx.value = -1;
		hasEmbeddedTextLayer.value = true;

		isLoadingDoc.value = true;
		try {
			const loadingTask = pdfjsLib.getDocument({
				url: `/api/files/${target.meeting_id}`,
				rangeChunkSize: 65536,
			});
			const doc = await loadingTask.promise;
			pdfDoc.value = doc;
			loadedMeetingId.value = target.meeting_id;
			totalPages.value = doc.numPages;

			const pageNum = Math.min(
				Math.max(1, target.start_page),
				doc.numPages,
			);
			currentPage.value = pageNum;
			await renderPage(pageNum);

			if (pdfSearchQuery.value.trim()) {
				void runPdfKeywordSearch(pdfSearchQuery.value);
			}
		} catch (err: unknown) {
			console.error('載入原始 PDF 失敗:', err);
			loadError.value =
				err instanceof Error ? err.message : '無法載入原始 PDF 檔案';
		} finally {
			isLoadingDoc.value = false;
		}
	}

	async function goToPage(pageNum: number) {
		if (!pdfDoc.value) return;
		const clamped = Math.min(Math.max(1, pageNum), totalPages.value);
		if (clamped === currentPage.value) return;
		currentPage.value = clamped;
		await renderPage(clamped);
	}

	async function adjustZoom(delta: number) {
		const next = Math.min(
			2.4,
			Math.max(0.7, Number((scale.value + delta).toFixed(2))),
		);
		if (next === scale.value) return;
		scale.value = next;
		if (pdfDoc.value) {
			await renderPage(currentPage.value, false);
		}
	}

	watch(pdfSearchQuery, (val) => {
		if (searchDebounceTimer) clearTimeout(searchDebounceTimer);
		if (!val.trim()) {
			searchMatches.value = [];
			activeMatchIdx.value = -1;
			return;
		}
		searchDebounceTimer = setTimeout(() => {
			void runPdfKeywordSearch(val);
		}, 250);
	});

	watch(
		() => [
			props.isOpen,
			props.target?.mode,
			props.target?.refId,
			props.target?.meeting_id,
			props.target?.start_page,
			props.target?.end_page,
		],
		async ([open]) => {
			if (open && props.target) {
				await loadAndJumpToTarget(props.target);
			}
		},
		{ immediate: true },
	);

	onBeforeUnmount(() => {
		if (searchDebounceTimer) clearTimeout(searchDebounceTimer);
		if (activeRenderTask) {
			activeRenderTask.cancel();
		}
		if (pdfDoc.value) {
			void pdfDoc.value.destroy();
		}
	});
</script>

<template>
	<aside
		v-if="isOpen"
		class="flex h-full flex-col border-l border-slate-200 bg-slate-900 text-slate-100 shadow-xl"
	>
		<!-- 頂部會議資訊與關閉列 -->
		<div
			class="flex items-start justify-between gap-3 border-b border-slate-800 bg-slate-950 px-4 py-3"
		>
			<div class="min-w-0 flex-1">
				<div class="flex items-center gap-2 text-xs text-slate-400">
					<span
						v-if="target && isReferenceMode"
						class="rounded px-1.5 py-0.5 text-[11px] font-bold"
						:class="
							target.item_type === 'announcement'
								? 'bg-teal-500/20 text-teal-300 ring-1 ring-teal-400/40'
								: 'bg-indigo-500/20 text-indigo-300 ring-1 ring-indigo-400/40'
						"
					>
						{{ itemTypeDisplay }}
					</span>
					<span
						v-else-if="target"
						class="rounded bg-slate-800 px-1.5 py-0.5 text-[11px] font-semibold text-slate-300"
					>
						整份會議紀錄檢視
					</span>
					<span class="font-mono">{{
						target?.meeting_date ?? '日期未載明'
					}}</span>
					<span
						v-if="target?.proposal_code"
						class="truncate rounded bg-slate-800 px-1.5 py-0.5 text-slate-300"
					>
						{{ target.proposal_code }}
					</span>
				</div>
				<h3
					class="mt-0.5 truncate text-sm font-bold text-white"
					:title="target?.meeting_title"
				>
					{{ target?.meeting_title ?? '原始會議紀錄檢視器' }}
				</h3>
			</div>

			<div class="flex shrink-0 items-center gap-1.5">
				<a
					v-if="target"
					:href="rawPdfUrl"
					target="_blank"
					rel="noopener noreferrer"
					title="於新分頁開啟完整 PDF"
					class="flex h-8 w-8 items-center justify-center rounded-lg text-slate-400 transition hover:bg-slate-800 hover:text-white"
				>
					<ExternalLink class="h-4 w-4" />
				</a>
				<button
					type="button"
					title="收合 PDF 檢視器"
					class="flex h-8 w-8 items-center justify-center rounded-lg text-slate-400 transition hover:bg-slate-800 hover:text-white cursor-pointer"
					@click="emit('close')"
				>
					<X class="h-4 w-4" />
				</button>
			</div>
		</div>

		<!-- 引用頁碼區間高亮提示橫幅（僅在點選 [REF:id] 引用時顯示） -->
		<div
			v-if="target && isReferenceMode"
			class="flex flex-wrap items-center justify-between gap-2 border-b px-4 py-2 text-xs transition"
			:class="
				isWithinProposalRange
					? 'border-indigo-500/40 bg-indigo-950/80 text-indigo-100'
					: 'border-slate-800 bg-slate-900 text-slate-300'
			"
		>
			<div class="flex flex-wrap items-center gap-2">
				<span class="font-semibold">
					{{ itemTypeDisplay }}對應原件頁碼：
					<strong class="font-mono text-amber-300">
						{{
							target.start_page === target.end_page
								? `第 ${target.start_page} 頁`
								: `第 ${target.start_page} – ${target.end_page} 頁`
						}}
					</strong>
				</span>

				<span
					v-if="isWithinProposalRange"
					class="rounded-full bg-emerald-500/20 px-2 py-0.5 text-[11px] font-semibold text-emerald-300 ring-1 ring-emerald-500/40"
				>
					目前位於該項目頁碼區間內
				</span>
				<button
					v-else
					type="button"
					class="rounded-full bg-indigo-600 px-2.5 py-0.5 text-[11px] font-semibold text-white hover:bg-indigo-500 cursor-pointer"
					@click="goToPage(target.start_page)"
				>
					跳回起始頁 P.{{ target.start_page }}
				</button>

				<span
					v-if="target.has_media"
					class="inline-flex items-center gap-1 rounded-full bg-amber-500/20 px-2 py-0.5 text-[11px] font-bold text-amber-300 ring-1 ring-amber-400/40"
				>
					<FileSpreadsheet class="h-3 w-3" />
					含附圖/表 — 請直接核對下方原件
				</span>
			</div>

			<!-- 多頁快速跳頁膠囊 -->
			<div
				v-if="proposalRangePages.length > 1"
				class="flex items-center gap-1"
			>
				<button
					v-for="p in proposalRangePages"
					:key="p"
					type="button"
					class="rounded px-1.5 py-0.5 font-mono text-[11px] transition cursor-pointer"
					:class="
						currentPage === p
							? 'bg-amber-400 font-bold text-slate-950'
							: 'bg-slate-800 text-slate-300 hover:bg-slate-700'
					"
					@click="goToPage(p)"
				>
					P.{{ p }}
				</button>
			</div>
		</div>

		<!-- 工具列：翻頁、縮放與 PDF 檔內關鍵字查詢 -->
		<div
			class="space-y-2 border-b border-slate-800 bg-slate-900/95 px-4 py-2 text-xs"
		>
			<div class="flex items-center justify-between gap-2">
				<div class="flex items-center gap-1.5">
					<button
						type="button"
						:disabled="currentPage <= 1 || isLoadingDoc"
						class="flex h-7 w-7 items-center justify-center rounded bg-slate-800 text-slate-200 transition hover:bg-slate-700 disabled:opacity-40 cursor-pointer"
						@click="goToPage(currentPage - 1)"
					>
						<ChevronLeft class="h-4 w-4" />
					</button>
					<span class="px-2 font-mono text-slate-200">
						P. {{ currentPage }} / {{ totalPages || '-' }}
					</span>
					<button
						type="button"
						:disabled="currentPage >= totalPages || isLoadingDoc"
						class="flex h-7 w-7 items-center justify-center rounded bg-slate-800 text-slate-200 transition hover:bg-slate-700 disabled:opacity-40 cursor-pointer"
						@click="goToPage(currentPage + 1)"
					>
						<ChevronRight class="h-4 w-4" />
					</button>
				</div>

				<div class="flex items-center gap-1.5">
					<button
						type="button"
						title="縮小"
						class="flex h-7 w-7 items-center justify-center rounded bg-slate-800 text-slate-200 hover:bg-slate-700 cursor-pointer"
						@click="adjustZoom(-0.15)"
					>
						<ZoomOut class="h-3.5 w-3.5" />
					</button>
					<span class="w-12 text-center font-mono text-slate-300">
						{{ Math.round(scale * 100) }}%
					</span>
					<button
						type="button"
						title="放大"
						class="flex h-7 w-7 items-center justify-center rounded bg-slate-800 text-slate-200 hover:bg-slate-700 cursor-pointer"
						@click="adjustZoom(0.15)"
					>
						<ZoomIn class="h-3.5 w-3.5" />
					</button>
				</div>
			</div>

			<!-- PDF 內嵌文字關鍵字搜尋列 -->
			<div class="flex items-center gap-1.5">
				<div class="relative flex-1">
					<Search
						class="pointer-events-none absolute top-1.5 left-2.5 h-3.5 w-3.5 text-slate-400"
					/>
					<input
						v-model="pdfSearchQuery"
						type="text"
						:disabled="isLoadingDoc || !pdfDoc"
						placeholder="於此 PDF 檔案內搜尋關鍵字... (Enter 下一筆)"
						class="w-full rounded-lg border border-slate-700 bg-slate-950 py-1 pr-24 pl-8 text-xs text-slate-100 placeholder:text-slate-500 focus:border-indigo-400 focus:outline-none disabled:opacity-50"
						@keydown="handleSearchKeydown"
					/>
					<div
						v-if="pdfSearchQuery.trim()"
						class="absolute inset-y-0 right-2 flex items-center gap-1 text-[11px]"
					>
						<Loader2
							v-if="isScanningText"
							class="h-3 w-3 animate-spin text-indigo-400"
						/>
						<span
							v-else-if="!hasEmbeddedTextLayer"
							class="text-amber-400"
							title="此早期掃描檔無內嵌文字層"
						>
							無文字層
						</span>
						<span
							v-else
							class="font-mono"
							:class="
								searchMatches.length > 0
									? 'text-amber-300'
									: 'text-rose-400'
							"
						>
							{{
								searchMatches.length > 0
									? `${activeMatchIdx + 1}/${searchMatches.length}`
									: '0 筆'
							}}
						</span>
						<button
							type="button"
							title="清除搜尋"
							class="text-slate-400 hover:text-white cursor-pointer"
							@click="clearPdfSearch"
						>
							<X class="h-3 w-3" />
						</button>
					</div>
				</div>

				<button
					type="button"
					title="上一筆命中 (Shift+Enter)"
					:disabled="searchMatches.length === 0"
					class="flex h-6.5 w-6.5 shrink-0 items-center justify-center rounded bg-slate-800 text-slate-200 transition hover:bg-slate-700 disabled:opacity-35 cursor-pointer"
					@click="stepSearchMatch(-1)"
				>
					<ChevronUp class="h-3.5 w-3.5" />
				</button>
				<button
					type="button"
					title="下一筆命中 (Enter)"
					:disabled="searchMatches.length === 0"
					class="flex h-6.5 w-6.5 shrink-0 items-center justify-center rounded bg-slate-800 text-slate-200 transition hover:bg-slate-700 disabled:opacity-35 cursor-pointer"
					@click="stepSearchMatch(1)"
				>
					<ChevronDown class="h-3.5 w-3.5" />
				</button>
			</div>
		</div>

		<!-- PDF Canvas 畫布與關鍵字高亮疊加層 -->
		<div
			ref="viewerScrollContainer"
			class="relative flex-1 overflow-auto bg-slate-800/90 p-4"
		>
			<div
				v-if="isLoadingDoc"
				class="flex h-full flex-col items-center justify-center gap-2 text-slate-300"
			>
				<Loader2 class="h-6 w-6 animate-spin text-indigo-400" />
				<span class="text-xs">正在載入原始 PDF 並定位頁碼...</span>
			</div>

			<div
				v-else-if="loadError"
				class="mx-auto max-w-md rounded-xl border border-rose-500/40 bg-rose-950/60 p-4 text-center text-xs text-rose-200"
			>
				{{ loadError }}
			</div>

			<div
				v-show="!isLoadingDoc && !loadError"
				class="flex justify-center"
			>
				<div
					class="relative rounded shadow-2xl transition"
					:class="
						isWithinProposalRange
							? 'ring-2 ring-amber-400/80'
							: 'ring-1 ring-black/20'
					"
					:style="{
						width: currentViewportSize.width
							? `${currentViewportSize.width}px`
							: undefined,
						height: currentViewportSize.height
							? `${currentViewportSize.height}px`
							: undefined,
					}"
				>
					<canvas ref="canvasEl" class="block bg-white" />

					<!-- 關鍵字高亮標示層 -->
					<div
						class="pointer-events-none absolute inset-0 overflow-hidden"
					>
						<div
							v-for="box in currentPageHighlightBoxes"
							:key="box.key"
							:data-active-pdf-match="
								box.isActive ? 'true' : 'false'
							"
							class="absolute rounded-xs transition-all"
							:class="
								box.isActive
									? 'bg-orange-500/45 ring-2 ring-orange-500'
									: 'bg-yellow-300/45 ring-1 ring-amber-400/60'
							"
							:style="{
								left: `${box.left}px`,
								top: `${box.top}px`,
								width: `${box.width}px`,
								height: `${box.height}px`,
							}"
						/>
					</div>

					<div
						v-if="isRenderingPage"
						class="absolute top-2 right-2 rounded-full bg-slate-900/75 px-2.5 py-1 text-[11px] text-white backdrop-blur-xs"
					>
						渲染中...
					</div>
				</div>
			</div>
		</div>
	</aside>
</template>
