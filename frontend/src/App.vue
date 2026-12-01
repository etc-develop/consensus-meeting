<script setup lang="ts">
	import { computed, ref } from 'vue';
	import {
		FileText,
		PanelLeftClose,
		PanelLeftOpen,
		PanelRightClose,
		PanelRightOpen,
		ShieldCheck,
	} from 'lucide-vue-next';
	import ChatTimeline from './components/ChatTimeline.vue';
	import MeetingsSidebar from './components/MeetingsSidebar.vue';
	import PdfViewerDrawer from './components/PdfViewerDrawer.vue';
	import { useChatStream } from './composables/useChatStream';
	import type {
		MeetingRecord,
		PdfViewerTarget,
		ReferenceMetadata,
	} from './types';

	const {
		messages,
		isGenerating,
		referencesMap,
		sendMessage,
		stopGeneration,
		clearConversation,
	} = useChatStream();

	const isSidebarOpen = ref(true);
	const isDrawerOpen = ref(false);
	const viewerTarget = ref<PdfViewerTarget | null>(null);

	const activeRefId = computed(() =>
		viewerTarget.value?.mode === 'reference'
			? viewerTarget.value.refId
			: null,
	);

	const activeMeetingId = computed(
		() => viewerTarget.value?.meeting_id ?? null,
	);

	function refToTarget(refMeta: ReferenceMetadata): PdfViewerTarget {
		return {
			mode: 'reference',
			refId: refMeta.id,
			meeting_id: refMeta.meeting_id,
			meeting_title: refMeta.meeting_title,
			meeting_date: refMeta.meeting_date,
			item_type: refMeta.item_type,
			proposal_code: refMeta.proposal_code,
			start_page: refMeta.start_page,
			end_page: refMeta.end_page,
			has_media: refMeta.has_media,
		};
	}

	function handleSelectReference(refMeta: ReferenceMetadata) {
		viewerTarget.value = refToTarget(refMeta);
		isDrawerOpen.value = true;
	}

	function handleSelectMeeting(meeting: MeetingRecord) {
		viewerTarget.value = {
			mode: 'document',
			refId: null,
			meeting_id: meeting.id,
			meeting_title: meeting.meeting_title,
			meeting_date: meeting.meeting_date,
			start_page: 1,
			end_page: meeting.total_pages,
		};
		isDrawerOpen.value = true;
	}

	function toggleDrawer() {
		if (!isDrawerOpen.value && !viewerTarget.value) {
			const latestCited = [...messages.value]
				.reverse()
				.find((m) => m.citedReferences && m.citedReferences.length > 0)
				?.citedReferences?.[0];
			if (latestCited) {
				viewerTarget.value = refToTarget(latestCited);
			} else {
				const firstId = Object.keys(referencesMap)[0];
				const fallbackMeta = firstId
					? referencesMap[Number(firstId)]
					: undefined;
				if (fallbackMeta) {
					viewerTarget.value = refToTarget(fallbackMeta);
				}
			}
		}
		isDrawerOpen.value = !isDrawerOpen.value;
	}
</script>

<template>
	<div class="flex h-screen w-screen flex-col overflow-hidden bg-slate-50">
		<!-- 頂部導覽列 -->
		<header>
			<div
				class="flex h-14 shrink-0 items-center justify-between border-b border-slate-200 bg-white px-3 sm:px-5">
				<div class="flex items-center gap-2.5">
					<div class="flex h-8 w-8 items-center justify-center rounded-lg bg-indigo-600 text-white">
						<FileText class="h-4 w-4" />
					</div>
					<div>
						<h1 class="text-sm font-bold text-slate-900 sm:text-base">
							一致性會議紀錄查詢及彙整平台
						</h1>
					</div>
				</div>

				<div class="flex items-center gap-2.5">
					<span
						class="hidden items-center gap-1 rounded-full border border-emerald-200 bg-emerald-50 px-2.5 py-1 text-xs font-medium text-emerald-700 lg:inline-flex">
						<ShieldCheck class="h-3.5 w-3.5" />
						本地推論保護 (On-Premise RAG)
					</span>
				</div>
			</div>
			<div
				class="flex h-10 shrink-0 items-center justify-between border-b border-slate-200 bg-white px-3 sm:px-5">
				<button type="button" :title="isSidebarOpen ? '收合歷次會議列表' : '展開歷次會議列表'
					" class="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5 text-xs font-semibold text-slate-700 transition hover:bg-slate-100 cursor-pointer"
					@click="isSidebarOpen = !isSidebarOpen">
					<PanelLeftClose v-if="isSidebarOpen" class="h-4 w-4 text-indigo-600" />
					<PanelLeftOpen v-else class="h-4 w-4 text-indigo-600" />
					<span class="hidden sm:inline">會議列表</span>
				</button>
				<button v-if="viewerTarget || Object.keys(referencesMap).length > 0" type="button"
					class="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-slate-50 px-3 py-1.5 text-xs font-semibold text-slate-700 transition hover:bg-slate-100 cursor-pointer"
					@click="toggleDrawer">
					<PanelRightClose v-if="isDrawerOpen" class="h-4 w-4 text-indigo-600" />
					<PanelRightOpen v-else class="h-4 w-4 text-indigo-600" />
					<span>{{
						isDrawerOpen ? '收合檢視器' : '展開檢視器'
					}}</span>
				</button>
			</div>
		</header>

		<!-- 三欄主工作區：左側可收合會議列表 Sidebar + 中間對話沿革時間軸 + 右側 PDF.js 檢視器 -->
		<main class="relative flex min-h-0 flex-1 overflow-hidden">
			<!-- 左側會議紀錄 Sidebar -->
			<section v-if="isSidebarOpen"
				class="fixed inset-y-14 left-0 z-30 w-72 shrink-0 md:static md:inset-auto md:w-72 xl:w-80">
				<MeetingsSidebar :is-open="isSidebarOpen" :active-meeting-id="activeMeetingId"
					@close="isSidebarOpen = false" @select-meeting="handleSelectMeeting" />
			</section>

			<!-- 中間對話與沿革時間軸 -->
			<section class="h-full min-w-0 flex-1 transition-all duration-200">
				<ChatTimeline :messages="messages" :is-generating="isGenerating" :references-map="referencesMap"
					:active-ref-id="activeRefId" @send="sendMessage" @stop="stopGeneration" @clear="clearConversation"
					@select-ref="handleSelectReference" />
			</section>

			<!-- 右側 PDF.js 原件檢視與檔內搜尋 Drawer -->
			<section v-if="isDrawerOpen"
				class="fixed inset-y-14 right-0 z-30 w-full sm:w-[75%] lg:static lg:inset-auto lg:w-[42%]">
				<PdfViewerDrawer :is-open="isDrawerOpen" :target="viewerTarget" @close="isDrawerOpen = false" />
			</section>
		</main>
	</div>
</template>
