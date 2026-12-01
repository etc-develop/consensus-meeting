<script setup lang="ts">
	import { computed, onMounted, reactive, ref } from 'vue';
	import {
		AlertTriangle,
		CheckCircle2,
		Edit3,
		FileText,
		Loader2,
		Plus,
		RefreshCw,
		Save,
		Search,
		Trash2,
		X,
	} from 'lucide-vue-next';
	import PdfViewerDrawer from './PdfViewerDrawer.vue';
	import type {
		AdminProposalItem,
		MeetingRecord,
		PaginatedMeetingsResponse,
		PdfViewerTarget,
	} from '../types';

	type StatusFilter = 'NEEDS_REVIEW' | 'PUBLISHED' | 'ALL';

	const statusFilter = ref<StatusFilter>('NEEDS_REVIEW');
	const searchQuery = ref('');
	const meetings = ref<MeetingRecord[]>([]);
	const totalMeetings = ref(0);
	const isLoadingMeetings = ref(false);
	const selectedMeeting = ref<MeetingRecord | null>(null);

	const proposals = ref<AdminProposalItem[]>([]);
	const isLoadingProposals = ref(false);
	const isPublishing = ref(false);
	const isSavingProposal = ref(false);

	const bannerMessage = ref<{ type: 'success' | 'error'; text: string } | null>(
		null,
	);

	const editMeta = reactive({
		meeting_title: '',
		meeting_date: '',
	});

	const editingProposalId = ref<number | 'new' | null>(null);
	const proposalForm = reactive({
		item_type: 'proposal' as 'proposal' | 'announcement',
		proposal_code: '',
		topic: '',
		description: '',
		resolution: '',
		start_page: 1,
		end_page: 1,
		has_media: false,
	});

	const isPdfOpen = ref(true);
	const viewerTarget = ref<PdfViewerTarget | null>(null);

	const statusTabs: { value: StatusFilter; label: string }[] = [
		{ value: 'NEEDS_REVIEW', label: '待覆核' },
		{ value: 'PUBLISHED', label: '已上架' },
		{ value: 'ALL', label: '全部' },
	];

	const canPublish = computed(
		() =>
			selectedMeeting.value !== null &&
			proposals.value.length > 0 &&
			!isPublishing.value,
	);

	function showBanner(type: 'success' | 'error', text: string) {
		bannerMessage.value = { type, text };
	}

	async function loadMeetings() {
		isLoadingMeetings.value = true;
		try {
			const params = new URLSearchParams({
				status: statusFilter.value,
				limit: '100',
				offset: '0',
			});
			const q = searchQuery.value.trim();
			if (q) {
				params.set('q', q);
			}
			const resp = await fetch(`/api/meetings?${params.toString()}`);
			if (!resp.ok) {
				throw new Error(await resp.text());
			}
			const data = (await resp.json()) as PaginatedMeetingsResponse;
			meetings.value = data.items;
			totalMeetings.value = data.total;

			if (selectedMeeting.value) {
				const updated = data.items.find(
					(m) => m.id === selectedMeeting.value?.id,
				);
				if (updated) {
					selectedMeeting.value = updated;
				}
			}
		} catch (err) {
			showBanner(
				'error',
				err instanceof Error ? err.message : '載入會議列表失敗',
			);
		} finally {
			isLoadingMeetings.value = false;
		}
	}

	async function selectMeeting(meeting: MeetingRecord) {
		selectedMeeting.value = meeting;
		editMeta.meeting_title = meeting.meeting_title;
		editMeta.meeting_date = meeting.meeting_date ?? '';
		editingProposalId.value = null;
		bannerMessage.value = null;

		viewerTarget.value = {
			mode: 'document',
			refId: null,
			meeting_id: meeting.id,
			meeting_title: meeting.meeting_title,
			meeting_date: meeting.meeting_date,
			start_page: 1,
			end_page: meeting.total_pages,
		};
		isPdfOpen.value = true;

		await loadProposals(meeting.id);
	}

	async function loadProposals(meetingId: number) {
		isLoadingProposals.value = true;
		try {
			const resp = await fetch(
				`/api/admin/meetings/${meetingId}/proposals`,
			);
			if (!resp.ok) {
				throw new Error(await resp.text());
			}
			proposals.value = (await resp.json()) as AdminProposalItem[];
		} catch (err) {
			showBanner(
				'error',
				err instanceof Error ? err.message : '載入議題明細失敗',
			);
		} finally {
			isLoadingProposals.value = false;
		}
	}

	function jumpToProposalPdf(item: AdminProposalItem) {
		if (!selectedMeeting.value) return;
		viewerTarget.value = {
			mode: 'reference',
			refId: item.id,
			meeting_id: selectedMeeting.value.id,
			meeting_title: selectedMeeting.value.meeting_title,
			meeting_date: selectedMeeting.value.meeting_date,
			item_type: item.item_type,
			proposal_code: item.proposal_code,
			start_page: item.start_page,
			end_page: item.end_page,
			has_media: item.has_media,
		};
		isPdfOpen.value = true;
	}

	function startCreateProposal() {
		editingProposalId.value = 'new';
		proposalForm.item_type = 'proposal';
		proposalForm.proposal_code = '';
		proposalForm.topic = '';
		proposalForm.description = '';
		proposalForm.resolution = '';
		proposalForm.start_page = 1;
		proposalForm.end_page = 1;
		proposalForm.has_media = false;
	}

	function startEditProposal(item: AdminProposalItem) {
		editingProposalId.value = item.id;
		proposalForm.item_type = item.item_type;
		proposalForm.proposal_code = item.proposal_code ?? '';
		proposalForm.topic = item.topic;
		proposalForm.description = item.description ?? '';
		proposalForm.resolution = item.resolution;
		proposalForm.start_page = item.start_page;
		proposalForm.end_page = item.end_page;
		proposalForm.has_media = item.has_media;
	}

	function cancelEditProposal() {
		editingProposalId.value = null;
	}

	async function saveProposal() {
		if (!selectedMeeting.value || editingProposalId.value === null) return;
		isSavingProposal.value = true;
		bannerMessage.value = null;

		const body = {
			item_type: proposalForm.item_type,
			proposal_code: proposalForm.proposal_code.trim() || null,
			topic: proposalForm.topic,
			description: proposalForm.description,
			resolution:
				proposalForm.item_type === 'announcement'
					? ''
					: proposalForm.resolution,
			start_page: Number(proposalForm.start_page),
			end_page: Number(proposalForm.end_page),
			has_media: proposalForm.has_media,
		};

		try {
			const isNew = editingProposalId.value === 'new';
			const url = isNew
				? `/api/admin/meetings/${selectedMeeting.value.id}/proposals`
				: `/api/admin/proposals/${editingProposalId.value}`;
			const resp = await fetch(url, {
				method: isNew ? 'POST' : 'PUT',
				headers: { 'Content-Type': 'application/json' },
				body: JSON.stringify(body),
			});
			if (!resp.ok) {
				throw new Error(await resp.text());
			}
			editingProposalId.value = null;
			await loadProposals(selectedMeeting.value.id);
			await loadMeetings();
			showBanner('success', isNew ? '已新增項目並儲存' : '已更新項目內容');
		} catch (err) {
			showBanner(
				'error',
				err instanceof Error ? err.message : '儲存項目失敗',
			);
		} finally {
			isSavingProposal.value = false;
		}
	}

	async function deleteProposal(item: AdminProposalItem) {
		if (!selectedMeeting.value) return;
		if (!window.confirm(`確定要刪除「${item.topic.slice(0, 30)}」嗎？`)) {
			return;
		}
		try {
			const resp = await fetch(`/api/admin/proposals/${item.id}`, {
				method: 'DELETE',
			});
			if (!resp.ok) {
				throw new Error(await resp.text());
			}
			await loadProposals(selectedMeeting.value.id);
			await loadMeetings();
			showBanner('success', '已刪除該項目');
		} catch (err) {
			showBanner(
				'error',
				err instanceof Error ? err.message : '刪除項目失敗',
			);
		}
	}

	async function publishSelectedMeeting() {
		if (!selectedMeeting.value) return;
		isPublishing.value = true;
		bannerMessage.value = null;

		try {
			const resp = await fetch(
				`/api/admin/meetings/${selectedMeeting.value.id}/publish`,
				{
					method: 'POST',
					headers: { 'Content-Type': 'application/json' },
					body: JSON.stringify({
						meeting_title: editMeta.meeting_title.trim() || null,
						meeting_date: editMeta.meeting_date.trim() || null,
					}),
				},
			);
			if (!resp.ok) {
				throw new Error(await resp.text());
			}
			showBanner(
				'success',
				`會議「${editMeta.meeting_title}」已核准上架為 PUBLISHED`,
			);
			await loadMeetings();
			if (statusFilter.value === 'NEEDS_REVIEW') {
				selectedMeeting.value = null;
				proposals.value = [];
			}
		} catch (err) {
			showBanner(
				'error',
				err instanceof Error ? err.message : '核准上架失敗',
			);
		} finally {
			isPublishing.value = false;
		}
	}

	function switchStatusFilter(next: StatusFilter) {
		statusFilter.value = next;
		selectedMeeting.value = null;
		proposals.value = [];
		void loadMeetings();
	}

	onMounted(() => {
		void loadMeetings();
	});
</script>

<template>
	<div class="flex h-screen w-screen flex-col overflow-hidden bg-slate-100">
		<!-- 獨立管理後台頂部列 -->
		<header
			class="flex h-14 shrink-0 items-center justify-between border-b border-slate-200 bg-slate-900 px-5 text-white">
			<div class="flex items-center gap-3">
				<div
					class="flex h-8 w-8 items-center justify-center rounded-lg bg-amber-500 text-slate-950">
					<AlertTriangle class="h-4 w-4" />
				</div>
				<div>
					<h1 class="text-sm font-bold sm:text-base">
						一致性會議紀錄 · 人工覆核與上架後台
					</h1>
				</div>
			</div>
			<div class="flex items-center gap-3 text-xs text-slate-300">
				<span>獨立覆核介面（僅管理員使用）</span>
				<a href="/"
					class="rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 font-medium text-slate-200 transition hover:bg-slate-700">
					返回前台查詢
				</a>
			</div>
		</header>

		<main class="flex min-h-0 flex-1 overflow-hidden">
			<!-- 左側：會議清單與狀態篩選 -->
			<aside
				class="flex w-80 shrink-0 flex-col border-r border-slate-200 bg-white">
				<div class="space-y-2.5 border-b border-slate-200 p-3">
					<div class="grid grid-cols-3 gap-1 rounded-lg bg-slate-100 p-1">
						<button v-for="tab in statusTabs" :key="tab.value"
							type="button"
							class="rounded-md px-2 py-1.5 text-xs font-semibold transition cursor-pointer"
							:class="statusFilter === tab.value
								? 'bg-white text-slate-900 shadow-xs'
								: 'text-slate-600 hover:text-slate-900'"
							@click="switchStatusFilter(tab.value)">
							{{ tab.label }}
						</button>
					</div>

					<div class="flex items-center gap-1.5">
						<div class="relative flex-1">
							<Search
								class="pointer-events-none absolute left-2.5 top-2.5 h-3.5 w-3.5 text-slate-400" />
							<input v-model="searchQuery" type="text"
								placeholder="搜尋會議名稱或日期..."
								class="w-full rounded-lg border border-slate-200 bg-slate-50 py-1.5 pl-8 pr-2.5 text-xs text-slate-800 focus:border-indigo-500 focus:bg-white focus:outline-none"
								@keydown.enter="loadMeetings" />
						</div>
						<button type="button" title="重新整理"
							class="flex h-8 w-8 items-center justify-center rounded-lg border border-slate-200 bg-white text-slate-600 hover:bg-slate-50 cursor-pointer"
							@click="loadMeetings">
							<RefreshCw class="h-3.5 w-3.5"
								:class="isLoadingMeetings ? 'animate-spin' : ''" />
						</button>
					</div>

					<div class="text-[11px] text-slate-500">
						共 {{ totalMeetings }} 筆紀錄
					</div>
				</div>

				<div class="flex-1 overflow-y-auto divide-y divide-slate-100">
					<div v-if="isLoadingMeetings"
						class="flex items-center justify-center py-10 text-xs text-slate-500">
						<Loader2 class="mr-2 h-4 w-4 animate-spin" />
						載入中...
					</div>
					<div v-else-if="meetings.length === 0"
						class="px-4 py-10 text-center text-xs text-slate-400">
						此狀態下目前沒有會議紀錄
					</div>
					<button v-for="m in meetings" :key="m.id" type="button"
						class="flex w-full flex-col gap-1 px-3.5 py-3 text-left transition cursor-pointer"
						:class="selectedMeeting?.id === m.id
							? 'bg-indigo-50/80 border-l-4 border-l-indigo-600'
							: 'hover:bg-slate-50'"
						@click="selectMeeting(m)">
						<div class="flex items-center justify-between gap-2">
							<span class="font-mono text-[11px] text-slate-500">
								#{{ m.id }} · {{ m.meeting_date ?? '未載明日期' }}
							</span>
							<span class="rounded-full px-2 py-0.5 text-[10px] font-bold"
								:class="m.status === 'PUBLISHED'
									? 'bg-emerald-100 text-emerald-800'
									: 'bg-amber-100 text-amber-800'">
								{{ m.status }}
							</span>
						</div>
						<div class="line-clamp-2 text-xs font-semibold text-slate-900">
							{{ m.meeting_title }}
						</div>
						<div class="flex items-center gap-2 text-[11px] text-slate-500">
							<span>{{ m.total_pages }} 頁</span>
							<span>·</span>
							<span>議題 {{ m.discussion_count }} / 宣導 {{ m.announcement_count }}</span>
						</div>
						<div v-if="m.review_reason"
							class="line-clamp-2 rounded bg-amber-50 px-2 py-1 text-[11px] text-amber-800">
							{{ m.review_reason }}
						</div>
					</button>
				</div>
			</aside>

			<!-- 中間：覆核原因、會議資訊與切分明細編輯 -->
			<section class="flex min-w-0 flex-1 flex-col overflow-hidden bg-slate-50">
				<div v-if="!selectedMeeting"
					class="flex flex-1 flex-col items-center justify-center px-6 text-center text-slate-400">
					<FileText class="mb-3 h-10 w-10 text-slate-300" />
					<p class="text-sm font-medium text-slate-600">
						請從左側選擇一筆待覆核會議紀錄
					</p>
					<p class="mt-1 text-xs">
						可檢視異常原因、對照右側原件 PDF 修改或補齊切分明細，完成後一鍵核准上架。
					</p>
				</div>

				<template v-else>
					<!-- 會議資訊與上架列 -->
					<div class="shrink-0 space-y-3 border-b border-slate-200 bg-white p-4">
						<div v-if="bannerMessage"
							class="flex items-center justify-between rounded-lg px-3 py-2 text-xs font-medium"
							:class="bannerMessage.type === 'success'
								? 'bg-emerald-50 text-emerald-800 border border-emerald-200'
								: 'bg-rose-50 text-rose-800 border border-rose-200'">
							<span>{{ bannerMessage.text }}</span>
							<button type="button" class="cursor-pointer"
								@click="bannerMessage = null">
								<X class="h-3.5 w-3.5" />
							</button>
						</div>

						<div class="flex flex-wrap items-end justify-between gap-3">
							<div class="flex min-w-0 flex-1 flex-wrap gap-3">
								<div class="min-w-[240px] flex-1">
									<label class="mb-1 block text-[11px] font-semibold text-slate-500">
										會議名稱
									</label>
									<input v-model="editMeta.meeting_title" type="text"
										class="w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs text-slate-900 focus:border-indigo-500 focus:outline-none" />
								</div>
								<div class="w-40">
									<label class="mb-1 block text-[11px] font-semibold text-slate-500">
										會議日期 (YYYY-MM-DD)
									</label>
									<input v-model="editMeta.meeting_date" type="date"
										class="w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs text-slate-900 focus:border-indigo-500 focus:outline-none" />
								</div>
							</div>

							<div class="flex items-center gap-2">
								<button type="button"
									class="inline-flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-50 cursor-pointer"
									@click="startCreateProposal">
									<Plus class="h-3.5 w-3.5" />
									新增項目
								</button>
								<button type="button" :disabled="!canPublish"
									class="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3.5 py-1.5 text-xs font-semibold text-white shadow-xs hover:bg-emerald-700 disabled:cursor-not-allowed disabled:opacity-50 cursor-pointer"
									@click="publishSelectedMeeting">
									<Loader2 v-if="isPublishing"
										class="h-3.5 w-3.5 animate-spin" />
									<CheckCircle2 v-else class="h-3.5 w-3.5" />
									核准上架 (PUBLISHED)
								</button>
							</div>
						</div>

						<div v-if="selectedMeeting.review_reason"
							class="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900">
							<AlertTriangle class="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
							<div>
								<span class="font-semibold">待覆核原因：</span>
								<span>{{ selectedMeeting.review_reason }}</span>
							</div>
						</div>
					</div>

					<!-- 項目編輯／新增表單 + 項目清單 -->
					<div class="flex-1 overflow-y-auto p-4 space-y-3">
						<div v-if="editingProposalId !== null"
							class="rounded-xl border-2 border-indigo-300 bg-white p-4 shadow-sm space-y-3">
							<div class="flex items-center justify-between">
								<h3 class="text-xs font-bold text-indigo-900">
									{{ editingProposalId === 'new' ? '新增討論議題 / 宣導事項' : `編輯項目 #${editingProposalId}` }}
								</h3>
								<button type="button"
									class="text-slate-400 hover:text-slate-600 cursor-pointer"
									@click="cancelEditProposal">
									<X class="h-4 w-4" />
								</button>
							</div>

							<div class="grid grid-cols-2 gap-3 sm:grid-cols-4">
								<div>
									<label class="mb-1 block text-[11px] font-semibold text-slate-600">類型</label>
									<select v-model="proposalForm.item_type"
										class="w-full rounded-lg border border-slate-300 px-2 py-1.5 text-xs">
										<option value="proposal">討論議題 (proposal)</option>
										<option value="announcement">宣導事項 (announcement)</option>
									</select>
								</div>
								<div>
									<label class="mb-1 block text-[11px] font-semibold text-slate-600">案號 / 單位</label>
									<input v-model="proposalForm.proposal_code" type="text"
										placeholder="如：議題一、宣導事項一"
										class="w-full rounded-lg border border-slate-300 px-2 py-1.5 text-xs" />
								</div>
								<div>
									<label class="mb-1 block text-[11px] font-semibold text-slate-600">起始頁</label>
									<input v-model.number="proposalForm.start_page" type="number" min="1"
										:max="selectedMeeting.total_pages"
										class="w-full rounded-lg border border-slate-300 px-2 py-1.5 text-xs" />
								</div>
								<div>
									<label class="mb-1 block text-[11px] font-semibold text-slate-600">結束頁</label>
									<input v-model.number="proposalForm.end_page" type="number" min="1"
										:max="selectedMeeting.total_pages"
										class="w-full rounded-lg border border-slate-300 px-2 py-1.5 text-xs" />
								</div>
							</div>

							<div>
								<label class="mb-1 block text-[11px] font-semibold text-slate-600">主題 / 案由 (必填)</label>
								<input v-model="proposalForm.topic" type="text"
									class="w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs" />
							</div>

							<div>
								<label class="mb-1 block text-[11px] font-semibold text-slate-600">
									{{ proposalForm.item_type === 'announcement' ? '宣導內容原文 (必填)' : '說明原文' }}
								</label>
								<textarea v-model="proposalForm.description" rows="4"
									class="w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs" />
							</div>

							<div v-if="proposalForm.item_type === 'proposal'">
								<label class="mb-1 block text-[11px] font-semibold text-slate-600">決議 / 結論原文 (必填)</label>
								<textarea v-model="proposalForm.resolution" rows="4"
									class="w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs" />
							</div>

							<div class="flex items-center justify-between pt-1">
								<label class="inline-flex items-center gap-2 text-xs text-slate-700 cursor-pointer">
									<input v-model="proposalForm.has_media" type="checkbox" />
									<span>含附圖或複雜表格 (has_media)</span>
								</label>
								<div class="flex items-center gap-2">
									<button type="button"
										class="rounded-lg border border-slate-300 px-3 py-1.5 text-xs font-medium text-slate-600 hover:bg-slate-50 cursor-pointer"
										@click="cancelEditProposal">
										取消
									</button>
									<button type="button" :disabled="isSavingProposal"
										class="inline-flex items-center gap-1 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-indigo-700 disabled:opacity-50 cursor-pointer"
										@click="saveProposal">
										<Loader2 v-if="isSavingProposal"
											class="h-3.5 w-3.5 animate-spin" />
										<Save v-else class="h-3.5 w-3.5" />
										儲存項目
									</button>
								</div>
							</div>
						</div>

						<div v-if="isLoadingProposals"
							class="flex items-center justify-center py-10 text-xs text-slate-500">
							<Loader2 class="mr-2 h-4 w-4 animate-spin" />
							載入切分明細中...
						</div>

						<div v-else-if="proposals.length === 0"
							class="rounded-xl border border-dashed border-slate-300 bg-white p-8 text-center text-xs text-slate-500">
							此會議目前沒有任何已寫入的討論議題或宣導事項。您可以點擊上方「新增項目」手動補齊，或修正後重跑 ETL。
						</div>

						<div v-for="item in proposals" :key="item.id"
							class="rounded-xl border border-slate-200 bg-white p-4 shadow-2xs space-y-2">
							<div class="flex flex-wrap items-center justify-between gap-2">
								<div class="flex items-center gap-2">
									<span class="rounded-full px-2 py-0.5 text-[11px] font-bold"
										:class="item.item_type === 'announcement'
											? 'bg-teal-100 text-teal-800'
											: 'bg-indigo-100 text-indigo-800'">
										{{ item.item_type === 'announcement' ? '宣導事項' : '討論議題' }}
									</span>
									<span v-if="item.proposal_code"
										class="text-xs font-semibold text-slate-700">
										{{ item.proposal_code }}
									</span>
									<button type="button"
										class="rounded bg-slate-100 px-2 py-0.5 font-mono text-[11px] text-indigo-700 hover:bg-indigo-100 cursor-pointer"
										@click="jumpToProposalPdf(item)">
										P.{{ item.start_page === item.end_page ? item.start_page : `${item.start_page}-${item.end_page}` }}（跳轉 PDF）
									</button>
								</div>

								<div class="flex items-center gap-1.5">
									<button type="button"
										class="inline-flex items-center gap-1 rounded-md border border-slate-200 px-2 py-1 text-[11px] font-medium text-slate-600 hover:bg-slate-50 cursor-pointer"
										@click="startEditProposal(item)">
										<Edit3 class="h-3 w-3" />
										編輯
									</button>
									<button type="button"
										class="inline-flex items-center gap-1 rounded-md border border-rose-200 px-2 py-1 text-[11px] font-medium text-rose-600 hover:bg-rose-50 cursor-pointer"
										@click="deleteProposal(item)">
										<Trash2 class="h-3 w-3" />
										刪除
									</button>
								</div>
							</div>

							<div class="text-xs font-bold text-slate-900">
								{{ item.topic }}
							</div>

							<div v-if="item.description"
								class="whitespace-pre-wrap rounded-lg bg-slate-50 p-2.5 text-xs leading-relaxed text-slate-700">
								<span class="font-semibold text-slate-500">
									{{ item.item_type === 'announcement' ? '【宣導內容】' : '【說明】' }}
								</span>
								{{ item.description }}
							</div>

							<div v-if="item.item_type === 'proposal'"
								class="whitespace-pre-wrap rounded-lg bg-indigo-50/50 p-2.5 text-xs leading-relaxed text-slate-800">
								<span class="font-semibold text-indigo-700">【決議】</span>
								{{ item.resolution || '（空）' }}
							</div>
						</div>
					</div>
				</template>
			</section>

			<!-- 右側：原件 PDF 對照檢視器 -->
			<aside v-if="isPdfOpen && viewerTarget"
				class="w-[42%] max-w-[680px] min-w-[360px] shrink-0 border-l border-slate-200 bg-white">
				<PdfViewerDrawer :target="viewerTarget" :is-open="isPdfOpen"
					@close="isPdfOpen = false" />
			</aside>
		</main>
	</div>
</template>
