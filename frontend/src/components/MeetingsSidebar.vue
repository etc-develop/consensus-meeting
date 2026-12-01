<script setup lang="ts">
	import { onBeforeUnmount, onMounted, ref, watch } from 'vue';
	import {
		Calendar,
		FileText,
		FolderOpen,
		Loader2,
		PanelLeftClose,
		Search,
		X,
	} from 'lucide-vue-next';
	import type { MeetingRecord, PaginatedMeetingsResponse } from '../types';

	const props = defineProps<{
		isOpen: boolean;
		activeMeetingId: number | null;
	}>();

	const emit = defineEmits<{
		(e: 'close'): void;
		(e: 'select-meeting', meeting: MeetingRecord): void;
	}>();

	const PAGE_SIZE = 30;

	const searchKeyword = ref('');
	const meetings = ref<MeetingRecord[]>([]);
	const totalMeetings = ref(0);
	const hasMore = ref(false);
	const isLoadingInitial = ref(false);
	const isLoadingMore = ref(false);
	const errorMsg = ref<string | null>(null);

	let debounceTimer: ReturnType<typeof setTimeout> | null = null;
	let fetchSeq = 0;

	async function fetchMeetingsPage(reset: boolean) {
		const currentSeq = ++fetchSeq;
		const offset = reset ? 0 : meetings.value.length;

		if (reset) {
			isLoadingInitial.value = true;
			errorMsg.value = null;
		} else {
			isLoadingMore.value = true;
		}

		try {
			const params = new URLSearchParams({
				status: 'PUBLISHED',
				limit: String(PAGE_SIZE),
				offset: String(offset),
			});
			const kw = searchKeyword.value.trim();
			if (kw) {
				params.set('q', kw);
			}

			const resp = await fetch(`/api/meetings?${params.toString()}`);
			if (!resp.ok) {
				throw new Error(`載入會議清單失敗 (HTTP ${resp.status})`);
			}
			const data = (await resp.json()) as PaginatedMeetingsResponse;
			if (currentSeq !== fetchSeq) return;

			if (reset) {
				meetings.value = data.items;
			} else {
				meetings.value = [...meetings.value, ...data.items];
			}
			totalMeetings.value = data.total;
			hasMore.value = data.has_more;
		} catch (err: unknown) {
			if (currentSeq !== fetchSeq) return;
			errorMsg.value =
				err instanceof Error ? err.message : '無法載入會議紀錄列表';
		} finally {
			if (currentSeq === fetchSeq) {
				isLoadingInitial.value = false;
				isLoadingMore.value = false;
			}
		}
	}

	function handleScroll(event: Event) {
		const el = event.target as HTMLElement | null;
		if (
			!el ||
			isLoadingInitial.value ||
			isLoadingMore.value ||
			!hasMore.value
		)
			return;
		if (el.scrollTop + el.clientHeight >= el.scrollHeight - 120) {
			void fetchMeetingsPage(false);
		}
	}

	function clearSearch() {
		if (!searchKeyword.value) return;
		searchKeyword.value = '';
	}

	watch(searchKeyword, () => {
		if (debounceTimer) clearTimeout(debounceTimer);
		debounceTimer = setTimeout(() => {
			void fetchMeetingsPage(true);
		}, 250);
	});

	watch(
		() => props.isOpen,
		(open) => {
			if (
				open &&
				meetings.value.length === 0 &&
				!isLoadingInitial.value
			) {
				void fetchMeetingsPage(true);
			}
		},
	);

	onMounted(() => {
		if (props.isOpen) {
			void fetchMeetingsPage(true);
		}
	});

	onBeforeUnmount(() => {
		if (debounceTimer) clearTimeout(debounceTimer);
	});
</script>

<template>
	<aside
		v-if="isOpen"
		class="flex h-full w-full flex-col border-r border-slate-200 bg-white shadow-sm"
	>
		<!-- 頂部標題與收合按鈕 -->
		<div
			class="flex items-center justify-between border-b border-slate-100 px-3.5 py-3"
		>
			<div class="flex items-center gap-2">
				<FolderOpen class="h-4 w-4 text-indigo-600" />
				<span class="text-xs font-bold text-slate-800"
					>歷次會議紀錄列表</span
				>
				<span
					class="rounded-full bg-slate-100 px-2 py-0.5 font-mono text-[11px] font-semibold text-slate-600"
				>
					{{ totalMeetings }}
				</span>
			</div>
			<button
				type="button"
				title="收合會議紀錄側欄"
				class="flex h-7 w-7 items-center justify-center rounded-lg text-slate-400 transition hover:bg-slate-100 hover:text-slate-700 cursor-pointer"
				@click="emit('close')"
			>
				<PanelLeftClose class="h-4 w-4" />
			</button>
		</div>

		<!-- 關鍵字篩選列（篩選會議名稱與西元/民國日期） -->
		<div class="border-b border-slate-100 bg-slate-50/70 px-3 py-2.5">
			<div class="relative flex items-center">
				<Search
					class="pointer-events-none absolute left-2.5 h-3.5 w-3.5 text-slate-400"
				/>
				<input
					v-model="searchKeyword"
					type="text"
					placeholder="搜尋會議名稱或年份日期 (如 113年、太陽光電)..."
					class="w-full rounded-lg border border-slate-200 bg-white py-1.5 pr-7 pl-8 text-xs text-slate-800 placeholder:text-slate-400 focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-500/20"
				/>
				<button
					v-if="searchKeyword"
					type="button"
					title="清除關鍵字"
					class="absolute right-2 text-slate-400 hover:text-slate-600 cursor-pointer"
					@click="clearSearch"
				>
					<X class="h-3.5 w-3.5" />
				</button>
			</div>
			<div
				class="mt-1.5 flex items-center justify-between px-0.5 text-[11px] text-slate-400"
			>
				<span>依開會日期由新到舊排序</span>
				<span>點選直接檢視原件</span>
			</div>
		</div>

		<!-- 動態載入清單捲動區 -->
		<div class="flex-1 overflow-y-auto p-2" @scroll="handleScroll">
			<div
				v-if="isLoadingInitial"
				class="flex flex-col items-center justify-center gap-2 py-12 text-slate-400"
			>
				<Loader2 class="h-5 w-5 animate-spin text-indigo-500" />
				<span class="text-xs">正在載入會議紀錄...</span>
			</div>

			<div
				v-else-if="errorMsg"
				class="m-2 rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs text-rose-700"
			>
				{{ errorMsg }}
			</div>

			<div
				v-else-if="meetings.length === 0"
				class="py-12 text-center text-xs text-slate-400"
			>
				查無符合「{{ searchKeyword }}」的會議紀錄
			</div>

			<div v-else class="space-y-1">
				<button
					v-for="item in meetings"
					:key="item.id"
					type="button"
					class="group flex w-full flex-col gap-1 rounded-xl border p-2.5 text-left transition cursor-pointer"
					:class="
						activeMeetingId === item.id
							? 'border-indigo-500 bg-indigo-50/80 shadow-2xs'
							: 'border-transparent hover:border-slate-200 hover:bg-slate-50'
					"
					@click="emit('select-meeting', item)"
				>
					<div
						class="flex items-center justify-between gap-2 text-[11px]"
					>
						<span
							class="inline-flex items-center gap-1 font-mono font-medium"
							:class="
								activeMeetingId === item.id
									? 'text-indigo-700'
									: 'text-slate-500'
							"
						>
							<Calendar class="h-3 w-3 opacity-75" />
							{{ item.meeting_date ?? '日期未載明' }}
						</span>
						<span
							class="rounded bg-slate-100 px-1.5 py-0.2 font-mono text-[10px] text-slate-500"
						>
							共 {{ item.total_pages }} 頁
						</span>
					</div>

					<div
						class="line-clamp-2 text-xs leading-snug font-semibold"
						:class="
							activeMeetingId === item.id
								? 'text-indigo-950'
								: 'text-slate-800 group-hover:text-indigo-900'
						"
						:title="item.meeting_title"
					>
						{{ item.meeting_title }}
					</div>

					<div
						class="mt-0.5 flex items-center gap-1.5 text-[10px] text-slate-500"
					>
						<FileText class="h-3 w-3 text-slate-400" />
						<span v-if="item.discussion_count > 0"
							>議題 {{ item.discussion_count }}</span
						>
						<span
							v-if="
								item.discussion_count > 0 &&
								item.announcement_count > 0
							"
							>·</span
						>
						<span
							v-if="item.announcement_count > 0"
							class="text-teal-700"
						>
							宣導 {{ item.announcement_count }}
						</span>
					</div>
				</button>

				<div
					v-if="isLoadingMore"
					class="flex items-center justify-center gap-1.5 py-3 text-xs text-slate-400"
				>
					<Loader2 class="h-3.5 w-3.5 animate-spin text-indigo-500" />
					<span>載入更多會議紀錄...</span>
				</div>
			</div>
		</div>
	</aside>
</template>
