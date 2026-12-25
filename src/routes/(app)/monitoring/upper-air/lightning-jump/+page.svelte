<script lang="ts">
	import { onMount, onDestroy, getContext, tick } from 'svelte';
	import { page } from '$app/stores';

	import {
		getLightningPushes,
		getLightningPushImageUrl,
		type LightningPushSummary,
		type LightningJumpEventModel
	} from '$lib/apis/monitoring';

	import Spinner from '$lib/components/common/Spinner.svelte';
	import ImagePreview from '$lib/components/common/ImagePreview.svelte';

	const i18n = getContext('i18n');

	// 临时兜底样例数据：接口/网络异常拿不到真实数据时，先用这条把页面样式展示出来，
	// 方便预览效果。等真实数据链路稳定后，这段可以整段删掉（连同下面的 DEMO_PUSH_ID 判断）。
	const DEMO_PUSH_ID = 'demo-push-1';
	const FALLBACK_PUSH: LightningPushSummary = {
		id: DEMO_PUSH_ID,
		push_time: new Date(2026, 6, 26, 16, 13, 0).getTime() * 1_000_000,
		coverage_start: new Date(2026, 6, 26, 16, 6, 0).getTime() * 1_000_000,
		coverage_end: new Date(2026, 6, 26, 16, 6, 0).getTime() * 1_000_000,
		csv_path: 'demo',
		json_path: null,
		png_path: 'demo',
		created_at: 0,
		event_count: 1,
		events: [
			{
				id: 'demo-event-1',
				push_id: DEMO_PUSH_ID,
				cell_seq: '1',
				region: '沧州市黄骅市；沧州市孟村回族自治县',
				jump_times: '15:52',
				created_at: 0
			}
		]
	};

	const imageSrcFor = (push: LightningPushSummary) =>
		push.id === DEMO_PUSH_ID ? '/demo/lightning-sample.png' : getLightningPushImageUrl(push.id);

	let loading = true;
	let refreshing = false;
	// 数据库还没有任何真实数据（或接口异常）时进入兜底模式，展示上方的样例数据；
	// 一旦某次加载拿到了真实数据就永久退出兜底。
	let usingFallback = false;

	// 页面跟地面监测一样只看"当前状态"：永远展示最新一次推送的事件和图，
	// 历史推送不在这里展示。仅当从侧边栏播报深链进来（URL 带 push_id）且该推送
	// 还能查到时，优先展示深链指定的那次推送。
	let pinnedPushId: string | null = null;
	let displayPush: LightningPushSummary | null = null;
	let showFullscreen = false;

	let refreshTimer: ReturnType<typeof setInterval> | null = null;

	// 中文日期时间格式：X月X日X时X分（例如 7月26日16时06分）。
	const formatChineseTime = (ns: number | null) => {
		if (!ns) return '--';
		const d = new Date(ns / 1_000_000);
		const pad = (n: number) => String(n).padStart(2, '0');
		return `${d.getMonth() + 1}月${d.getDate()}日${pad(d.getHours())}时${pad(d.getMinutes())}分`;
	};

	// 地区用"；"分隔、跳增时刻用";"分隔，两边数量不一定相等（同一单体可能只给一个时刻
	// 但影响了好几个区县），按下标配对，多出来的地区复用最后一个时刻。
	const regionJumpPairs = (event: LightningJumpEventModel) => {
		const regions = (event.region || '')
			.split('；')
			.map((r) => r.trim())
			.filter(Boolean);
		const times = (event.jump_times || '')
			.split(';')
			.map((t) => t.trim())
			.filter(Boolean);
		return regions.map((region, i) => ({
			region,
			time: times[i] ?? times[times.length - 1] ?? '--'
		}));
	};

	const load = async () => {
		refreshing = true;
		try {
			// 后端按推送时间倒序返回，items[0] 即最新一次推送。多取几条是为了
			// 深链的 push_id 指向次新推送时也能命中。
			const res = await getLightningPushes(localStorage.token, { limit: 20 });
			const items = res.items;
			if (items.length > 0) {
				usingFallback = false;
				displayPush =
					(pinnedPushId ? items.find((p) => p.id === pinnedPushId) : null) ?? items[0];
				// 深链只决定首屏看哪次推送，用掉即失效；否则 60 秒自动刷新每轮都会
				// 重新钉回这次旧推送，页面就永远停在深链那一刻、新推送再也不出现。
				pinnedPushId = null;
			} else {
				usingFallback = true;
			}
		} catch (e) {
			console.error(e);
			if (!displayPush) usingFallback = true;
		}

		if (usingFallback) {
			// 临时兜底，见上方 FALLBACK_PUSH 注释。
			displayPush = FALLBACK_PUSH;
		}

		loading = false;
		refreshing = false;
	};

	onMount(async () => {
		pinnedPushId = $page.url.searchParams.get('push_id');
		// 深链带 event_id 时只做滚动定位，事件条目本身是纯展示、不做高亮。
		const eventIdParam = $page.url.searchParams.get('event_id');

		await load();

		if (eventIdParam) {
			await tick();
			const el = document.getElementById(`lightning-event-${eventIdParam}`);
			if (el) el.scrollIntoView({ behavior: 'smooth', block: 'center' });
		}

		refreshTimer = setInterval(() => load(), 60_000);
	});

	onDestroy(() => {
		if (refreshTimer) clearInterval(refreshTimer);
	});
</script>

<div class="flex flex-1 min-h-0 gap-3">
	{#if loading}
		<div class="flex-1 flex items-center justify-center">
			<Spinner />
		</div>
	{:else}
		<!-- 左侧：最新一次推送的跳增事件 -->
		<div
			class="w-64 shrink-0 flex flex-col rounded-xl border border-gray-100 dark:border-gray-800 overflow-hidden"
		>
			<div
				class="flex items-center justify-between px-3 py-2 text-xs text-gray-400 dark:text-gray-500 border-b border-gray-100 dark:border-gray-800"
			>
				<span>{$i18n.t('Recent Events')}</span>
				<button
					class="hover:text-gray-600 dark:hover:text-gray-300 disabled:opacity-60 {refreshing
						? 'animate-pulse'
						: ''}"
					disabled={refreshing}
					on:click={() => load()}
				>
					{$i18n.t('Refresh')}
				</button>
			</div>

			{#if displayPush}
				<div
					class="px-3 py-2 text-xs text-gray-400 dark:text-gray-500 border-b border-gray-50 dark:border-gray-850"
				>
					{$i18n.t('Push Time')}
					{formatChineseTime(displayPush.coverage_start ?? displayPush.push_time)}
				</div>
			{/if}

			<div class="flex-1 overflow-y-auto scrollbar-thin">
				{#if !displayPush || displayPush.events.length === 0}
					<div
						class="flex items-center justify-center py-12 text-xs text-gray-400 dark:text-gray-500"
					>
						{$i18n.t('No data available yet')}
					</div>
				{:else}
					<!-- 页面永远只展示最新一次推送，事件条目是纯展示，不需要选中/高亮交互。 -->
					{#each displayPush.events as event (event.id)}
						<div
							id={`lightning-event-${event.id}`}
							class="w-full text-left px-3 py-2 border-b border-gray-50 dark:border-gray-850"
						>
							<div class="flex flex-col gap-0.5">
								{#each regionJumpPairs(event) as pair}
									<div class="text-sm leading-snug">
										<span>{pair.region}</span>
										<span class="text-xs text-amber-600 dark:text-amber-400"
											>· {$i18n.t('Jump Time')} {pair.time}</span
										>
									</div>
								{/each}
							</div>
						</div>
					{/each}
				{/if}
			</div>
		</div>

		<!-- 右侧：最新一次推送的 PNG 大图 -->
		<div
			class="flex-1 min-w-0 flex flex-col rounded-xl border border-gray-100 dark:border-gray-800 overflow-hidden"
		>
			<div class="flex-1 min-h-0 flex items-center justify-center p-3 overflow-auto">
				{#if displayPush?.png_path}
					<button
						class="max-w-full max-h-full cursor-zoom-in"
						on:click={() => (showFullscreen = true)}
					>
						<img
							src={imageSrcFor(displayPush)}
							alt={$i18n.t('Lightning Jump Warning')}
							class="max-w-full max-h-full object-contain rounded-lg"
						/>
					</button>
				{:else}
					<div class="text-sm text-gray-400 dark:text-gray-500">
						{$i18n.t('No data available yet')}
					</div>
				{/if}
			</div>
		</div>
	{/if}
</div>

{#if displayPush?.png_path}
	<ImagePreview
		bind:show={showFullscreen}
		src={imageSrcFor(displayPush)}
		alt={$i18n.t('Lightning Jump Warning')}
	/>
{/if}
