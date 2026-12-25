<script lang="ts">
	import { onDestroy, onMount, getContext } from 'svelte';
	import { toast } from 'svelte-sonner';
	import { fade } from 'svelte/transition';

	import { WEBUI_NAME, mobile, showSidebar } from '$lib/stores';
	import { markProductSeen, setProductLatest } from '$lib/stores/products';
	import { WEBUI_BASE_URL } from '$lib/constants';
	import {
		getProduct,
		getProductImageBlobUrl,
		getProductList,
		type ProductDetail,
		type ProductItem,
		type ProductKind
	} from '$lib/apis/products';

	import Spinner from '$lib/components/common/Spinner.svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import SidebarIcon from '$lib/components/icons/Sidebar.svelte';
	import ArrowPath from '$lib/components/icons/ArrowPath.svelte';
	import AlertSections from '$lib/components/products/AlertSections.svelte';
	import PanelBanner from '$lib/components/products/PanelBanner.svelte';

	const i18n = getContext('i18n');

	export let kind: ProductKind;
	export let title: string;
	/** 无产品时的提示语，留空则用通用文案 */
	export let emptyText: string = '';
	/** false 时只呈现最新一期，不显示历史期次列表 */
	export let showHistory: boolean = true;
	/** true 时左图右文双栏（配图产品用），false 时单栏 */
	export let split: boolean = false;

	// 列表每分钟自动刷新一次：两个推送服务都是分钟级扫描出新产品的
	const REFRESH_INTERVAL_MS = 60 * 1000;

	let loaded = false;
	let loadingDetail = false;
	let items: ProductItem[] = [];
	let selectedId: string | null = null;
	let detail: ProductDetail | null = null;
	let imageUrl: string | null = null;
	let showImageViewer = false;
	let refreshTimer: ReturnType<typeof setInterval> | null = null;

	type Section = {
		title: string;
		lines: string[];
		rows: [string, string][] | null;
	};

	/** 把推送原文拆成「标题 + 若干 ▶ 分段」。两个产品的文案格式一致，故共用一套解析。 */
	const parseAlertText = (text: string) => {
		let heading = '';
		const sections: Section[] = [];
		let current: Section | null = null;

		for (const raw of (text ?? '').split('\n')) {
			const line = raw.trim();
			if (!line) continue;

			if (line.startsWith('【')) {
				heading = line.replace(/[【】]/g, '');
				continue;
			}

			if (line.startsWith('▶')) {
				const content = line.slice(1).trim();
				const idx = content.indexOf('：');
				if (idx >= 0) {
					current = { title: content.slice(0, idx).trim(), lines: [], rows: null };
					const first = content.slice(idx + 1).trim();
					if (first) current.lines.push(first);
				} else {
					// 「具体影响乡镇（街道）如下」这类无冒号的分段，后续行是「区县：乡镇」明细
					current = { title: content, lines: [], rows: [] };
				}
				sections.push(current);
				continue;
			}

			if (!current) continue;

			if (current.rows) {
				const sep = line.includes('：') ? '：' : line.includes(':') ? ':' : '';
				if (sep) {
					const i = line.indexOf(sep);
					current.rows.push([line.slice(0, i).trim(), line.slice(i + 1).trim()]);
				} else {
					current.rows.push([line, '']);
				}
			} else {
				current.lines.push(line);
			}
		}

		return { heading, sections };
	};

	$: parsed = parseAlertText(detail?.text ?? '');
	// 标题形如「AI预报员短临提醒2026年8月15日14:30」，拆成产品名 + 发布时间两段展示
	$: headingMatch = parsed.heading.match(/^(.*?)(\d{4}年\d{1,2}月\d{1,2}日\d{1,2}:\d{2})$/);
	$: headingName = headingMatch?.[1] ?? parsed.heading;
	$: headingTime = headingMatch?.[2] ?? '';
	$: isLatest = !!selectedId && items.length > 0 && items[0].id === selectedId;

	/** 按日期把期次分组，列表里每天一个小标题。 */
	$: groups = items.reduce<{ date: string; label: string; items: ProductItem[] }[]>(
		(acc, item) => {
			const date = item.id.slice(0, 8);
			const last = acc[acc.length - 1];
			if (last && last.date === date) {
				last.items.push(item);
			} else {
				acc.push({
					date,
					label: `${Number(date.slice(4, 6))}月${Number(date.slice(6, 8))}日`,
					items: [item]
				});
			}
			return acc;
		},
		[]
	);

	const releaseImage = () => {
		if (imageUrl) {
			URL.revokeObjectURL(imageUrl);
			imageUrl = null;
		}
	};

	const selectProduct = async (id: string) => {
		if (loadingDetail) return;
		loadingDetail = true;
		selectedId = id;
		try {
			detail = await getProduct(localStorage.token, kind, id);
			releaseImage();
			if (detail?.has_image) {
				imageUrl = await getProductImageBlobUrl(localStorage.token, kind, id);
			}
			// 真正呈现出来才记为已读：若在这之前就标已读，一旦取详情失败/被并发跳过，
			// 侧边栏红点会消失但用户其实没看到这期。
			markProductSeen(kind, id);
		} catch (err) {
			toast.error(`${err}`);
			detail = null;
		} finally {
			loadingDetail = false;
		}
	};

	const loadList = async (keepSelection = true) => {
		const res = await getProductList(localStorage.token, kind).catch((err) => {
			toast.error(`${err}`);
			return null;
		});
		if (!res) return;

		const wasLatest = !selectedId || items[0]?.id === selectedId;
		items = res.items ?? [];

		if (items.length === 0) {
			selectedId = null;
			detail = null;
			releaseImage();
			return;
		}

		// 让侧边栏立刻知道最新编号，不必等它自己那一轮轮询
		setProductLatest(kind, items[0].id);

		// 停留在最新一期时自动跟随新产品；用户翻看历史期次时不打断
		const stillExists = selectedId && items.some((i) => i.id === selectedId);
		if (!keepSelection || !stillExists || wasLatest) {
			if (items[0].id !== selectedId) {
				await selectProduct(items[0].id);
			}
		}
	};

	/** 刷新按钮：重取列表，停留在历史期次时不跳走，只重读当前这期。 */
	const refreshAll = async () => {
		const before = selectedId;
		await loadList();
		if (selectedId && selectedId === before) {
			await selectProduct(selectedId);
		}
	};

	const copyText = async () => {
		if (!detail?.text) return;
		try {
			await navigator.clipboard.writeText(detail.text);
			toast.success($i18n.t('Copied to clipboard'));
		} catch (err) {
			toast.error(`${err}`);
		}
	};

	onMount(async () => {
		await loadList(false);
		loaded = true;
		refreshTimer = setInterval(() => loadList(), REFRESH_INTERVAL_MS);
	});

	onDestroy(() => {
		if (refreshTimer) clearInterval(refreshTimer);
		releaseImage();
	});
</script>

<svelte:head>
	<title>{title} • {$WEBUI_NAME}</title>
</svelte:head>

{#if showImageViewer && imageUrl}
	<button
		class="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-sm p-6 cursor-zoom-out"
		on:click={() => (showImageViewer = false)}
		transition:fade={{ duration: 100 }}
		aria-label={$i18n.t('Close')}
	>
		<img src={imageUrl} alt={title} class="max-h-full max-w-full rounded-xl shadow-2xl" />
	</button>
{/if}

<div class="flex flex-col w-full h-full max-h-full">
	<nav class="px-4 pt-2 pb-2 backdrop-blur-xl drag-region select-none shrink-0">
		<div class="flex items-center gap-2">
			{#if $mobile}
				<div class="{$showSidebar ? 'md:hidden' : ''} flex flex-none items-center">
					<Tooltip
						content={$showSidebar ? $i18n.t('Close Sidebar') : $i18n.t('Open Sidebar')}
						interactive={true}
					>
						<button
							class="cursor-pointer flex rounded-lg hover:bg-gray-100 dark:hover:bg-gray-850 transition"
							on:click={() => showSidebar.set(!$showSidebar)}
						>
							<div class="self-center p-1.5">
								<SidebarIcon />
							</div>
						</button>
					</Tooltip>
				</div>
			{/if}

			<div class="flex w-full items-center">
				<div class="flex items-center gap-2.5">
					<img
						src="{WEBUI_BASE_URL}/static/mascot-forecaster-avatar.png"
						alt=""
						class="h-12 w-auto shrink-0 object-contain select-none"
						draggable="false"
					/>
					<div class="flex flex-col justify-center leading-tight gap-0.5">
						<div class="flex items-center gap-1.5">
							<span class="text-base text-gray-900 dark:text-gray-100">{title}</span>
							{#if isLatest && showHistory}
								<span
									class="text-[0.625rem] leading-none px-1.5 py-1 rounded-full bg-emerald-50 dark:bg-emerald-500/10 text-emerald-600 dark:text-emerald-300 font-medium"
								>
									{$i18n.t('Latest')}
								</span>
							{/if}
						</div>
						{#if detail}
							<span class="text-xs text-gray-400 dark:text-gray-500 tabular-nums">
								{headingTime || detail.label}
							</span>
						{/if}
					</div>
				</div>

				<div class="ml-auto flex items-center gap-1.5">
					{#if detail}
						<button
							class="text-xs px-3 py-1.5 rounded-xl border border-gray-200/70 dark:border-gray-800 hover:bg-gray-50 dark:hover:bg-gray-850 transition text-gray-600 dark:text-gray-300 hover:text-gray-900 dark:hover:text-white font-medium"
							on:click={copyText}
						>
							{$i18n.t('Copy')}
						</button>
					{/if}
					<button
						class="flex items-center gap-1.5 text-xs px-3 py-1.5 rounded-xl border border-gray-200/70 dark:border-gray-800 hover:bg-gray-50 dark:hover:bg-gray-850 transition text-gray-600 dark:text-gray-300 hover:text-gray-900 dark:hover:text-white font-medium"
						on:click={refreshAll}
					>
						<ArrowPath className="size-3.5" strokeWidth="2" />
						<span class="hidden sm:inline">{$i18n.t('Refresh')}</span>
					</button>
				</div>
			</div>
		</div>
	</nav>

	{#if loaded}
		<div class="flex flex-1 min-h-0">
			<!-- 期次列表：只看最新 / 无产品时整栏不渲染 -->
			{#if showHistory && items.length > 0}
				<aside
					class="hidden md:flex flex-col w-56 shrink-0 pl-3 pr-1 pb-3 overflow-y-auto scrollbar-hidden"
				>
					{#each groups as group (group.date)}
						<div
							class="px-2 pt-2 pb-1 text-[0.6875rem] font-medium text-gray-400 dark:text-gray-500 sticky top-0 bg-white dark:bg-gray-900"
						>
							{group.label}
						</div>
						{#each group.items as item (item.id)}
							<button
								class="w-full flex items-center gap-2 px-2.5 py-2 mb-0.5 rounded-lg text-left transition {selectedId ===
								item.id
									? 'bg-emerald-50 dark:bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
									: 'hover:bg-gray-50 dark:hover:bg-gray-850 text-gray-600 dark:text-gray-300'}"
								on:click={() => selectProduct(item.id)}
							>
								<span
									class="size-1.5 rounded-full shrink-0 {selectedId === item.id
										? 'bg-emerald-500'
										: 'bg-gray-300 dark:bg-gray-700'}"
								></span>
								<span class="text-sm font-medium tabular-nums">{item.label.slice(6)}</span>
								{#if item.has_image}
									<svg
										xmlns="http://www.w3.org/2000/svg"
										fill="none"
										viewBox="0 0 24 24"
										stroke-width="1.8"
										stroke="currentColor"
										class="size-3.5 ml-auto opacity-50"
										><path
											stroke-linecap="round"
											stroke-linejoin="round"
											d="m2.25 15.75 5.159-5.159a2.25 2.25 0 0 1 3.182 0l5.159 5.159m-1.5-1.5 1.409-1.409a2.25 2.25 0 0 1 3.182 0l2.909 2.909M18 6h.008v.008H18V6Zm2.25 12H3.75A1.5 1.5 0 0 1 2.25 16.5v-9A1.5 1.5 0 0 1 3.75 6h16.5a1.5 1.5 0 0 1 1.5 1.5v9a1.5 1.5 0 0 1-1.5 1.5Z"
										/></svg
									>
								{/if}
							</button>
						{/each}
					{/each}
				</aside>
			{/if}

			<!-- 正文 -->
			<div class="flex-1 min-w-0 overflow-y-auto px-3 md:px-5 pb-6">
				{#if items.length === 0}
					<div class="h-full flex flex-col items-center justify-center text-center px-6">
						<img
							src="{WEBUI_BASE_URL}/static/mascot-forecaster.png"
							alt=""
							class="w-40 opacity-80 mb-2"
							draggable="false"
						/>
						<div class="text-sm font-medium text-gray-600 dark:text-gray-300">
							{emptyText || $i18n.t('No products yet')}
						</div>
					</div>
				{:else}
					<!-- 移动端期次快捷切换 -->
					{#if showHistory}
						<div class="md:hidden flex gap-1.5 overflow-x-auto scrollbar-hidden pb-2 pt-1">
							{#each items.slice(0, 20) as item (item.id)}
								<button
									class="shrink-0 px-2.5 py-1 rounded-full text-xs font-medium transition {selectedId ===
									item.id
										? 'bg-emerald-500 text-white'
										: 'bg-gray-100 dark:bg-gray-850 text-gray-600 dark:text-gray-300'}"
									on:click={() => selectProduct(item.id)}
								>
									{item.label}
								</button>
							{/each}
						</div>
					{/if}

					{#if loadingDetail}
						<div class="py-16 flex justify-center"><Spinner className="size-5" /></div>
					{:else if split}
						<!-- 左图右文：左「雷达实况」，右整段文案 -->
						<!-- 左右两栏固定等高、正好填满可视区：图片在框内等比缩放，文案在框内滚动 -->
						<div class="grid grid-cols-1 lg:grid-cols-2 gap-4 items-start pt-1">
							<div
								class="flex flex-col rounded-2xl overflow-hidden border border-gray-100 dark:border-gray-850 bg-white dark:bg-gray-900 shadow-sm shadow-black/[0.02] lg:h-[calc(100dvh-108px)]"
							>
								<PanelBanner title={$i18n.t('Radar Observation')} meta={headingTime} />
								{#if imageUrl}
									<button
										class="flex-1 min-h-0 w-full p-2 cursor-zoom-in"
										on:click={() => (showImageViewer = true)}
									>
										<img
											src={imageUrl}
											alt={$i18n.t('Radar Observation')}
											class="w-full h-full object-contain"
										/>
									</button>
								{:else}
									<div
										class="flex-1 min-h-0 flex items-center justify-center px-4 py-16 text-xs text-gray-400"
									>
										{$i18n.t('No radar image for this issue')}
									</div>
								{/if}
							</div>

							<div
								class="flex flex-col rounded-2xl overflow-hidden border border-gray-100 dark:border-gray-850 bg-white dark:bg-gray-900 shadow-sm shadow-black/[0.02] lg:h-[calc(100dvh-108px)]"
							>
								<PanelBanner title={headingName || title} meta={headingTime} />
								<div class="flex-1 min-h-0 overflow-y-auto px-4 py-3.5">
									{#if parsed.sections.length > 0}
										<AlertSections sections={parsed.sections} />
									{:else}
										<div
											class="text-sm whitespace-pre-wrap leading-relaxed text-gray-700 dark:text-gray-300"
										>
											{detail?.text ?? ''}
										</div>
									{/if}
								</div>
							</div>
						</div>
					{:else}
						<!-- 单栏：与短临提醒两栏同样的固定高度，文案在框内滚动 -->
						<div class="max-w-3xl mx-auto pt-1">
							<div
								class="flex flex-col rounded-2xl overflow-hidden border border-gray-100 dark:border-gray-850 bg-white dark:bg-gray-900 shadow-sm shadow-black/[0.02] lg:h-[calc(100dvh-108px)]"
							>
								<PanelBanner title={headingName || title} meta={headingTime} />
								<div class="flex-1 min-h-0 overflow-y-auto px-4 py-3.5">
									{#if parsed.sections.length > 0}
										<AlertSections sections={parsed.sections} />
									{:else}
										<div
											class="text-sm whitespace-pre-wrap leading-relaxed text-gray-700 dark:text-gray-300"
										>
											{detail?.text ?? ''}
										</div>
									{/if}
								</div>
							</div>
						</div>
					{/if}
				{/if}
			</div>
		</div>
	{:else}
		<div class="w-full h-full flex justify-center items-center">
			<Spinner className="size-5" />
		</div>
	{/if}
</div>
