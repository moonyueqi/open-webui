<script lang="ts">
	import { onMount, onDestroy, getContext } from 'svelte';

	import { getJjjLatest, getJjjImageUrl } from '$lib/apis/monitoring';

	import Spinner from '$lib/components/common/Spinner.svelte';
	import ImagePreview from '$lib/components/common/ImagePreview.svelte';

	const i18n = getContext('i18n');

	// 临时兜底样例图：数据湖目录还没挂载/暂时没有任何图时，先用样例图把页面效果
	// 展示出来。等真实数据链路稳定后，这段可以整段删掉。
	const DEMO_IMAGE_SRC = '/demo/jjj-sample.png';

	let loading = true;
	let refreshing = false;
	// 拿不到任何真实图时进入兜底模式；一旦拿到过真实图就永久退出兜底。
	let usingFallback = false;

	// 页面只看"当前状态"：永远展示数据湖里最新一张预警图。
	let filename: string | null = null;
	let takenAt: number | null = null;
	let showFullscreen = false;

	let refreshTimer: ReturnType<typeof setInterval> | null = null;

	$: imageSrc = usingFallback ? DEMO_IMAGE_SRC : filename ? getJjjImageUrl(filename) : null;

	// 中文日期时间格式：X月X日X时X分（例如 8月25日14时00分）。
	const formatChineseTime = (ns: number | null) => {
		if (!ns) return '--';
		const d = new Date(ns / 1_000_000);
		const pad = (n: number) => String(n).padStart(2, '0');
		return `${d.getMonth() + 1}月${d.getDate()}日${pad(d.getHours())}时${pad(d.getMinutes())}分`;
	};

	const load = async () => {
		refreshing = true;
		try {
			const res = await getJjjLatest(localStorage.token);
			if (res?.available && res.filename) {
				usingFallback = false;
				filename = res.filename;
				takenAt = res.taken_at;
			} else if (!filename) {
				usingFallback = true;
			}
		} catch (e) {
			console.error(e);
			if (!filename) usingFallback = true;
		}
		loading = false;
		refreshing = false;
	};

	onMount(async () => {
		await load();
		refreshTimer = setInterval(() => load(), 60_000);
	});

	onDestroy(() => {
		if (refreshTimer) clearInterval(refreshTimer);
	});
</script>

<div class="flex flex-col flex-1 min-h-0 gap-2">
	{#if loading}
		<div class="flex-1 flex items-center justify-center">
			<Spinner />
		</div>
	{:else}
		<div
			class="flex-1 min-h-0 flex flex-col rounded-xl border border-gray-100 dark:border-gray-800 overflow-hidden"
		>
			<div
				class="flex items-center justify-between px-3 py-2 text-xs text-gray-400 dark:text-gray-500 border-b border-gray-100 dark:border-gray-800"
			>
				<span>
					{$i18n.t('Push Time')}
					{usingFallback ? '--' : formatChineseTime(takenAt)}
				</span>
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

			<div class="flex-1 min-h-0 flex items-center justify-center p-3 overflow-auto">
				{#if imageSrc}
					<button
						class="max-w-full max-h-full cursor-zoom-in"
						on:click={() => (showFullscreen = true)}
					>
						<img
							src={imageSrc}
							alt={$i18n.t('Beijing-Tianjin-Hebei Alerts')}
							class="max-w-full max-h-[80vh] object-contain rounded-lg"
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

{#if imageSrc}
	<ImagePreview
		bind:show={showFullscreen}
		src={imageSrc}
		alt={$i18n.t('Beijing-Tianjin-Hebei Alerts')}
	/>
{/if}
