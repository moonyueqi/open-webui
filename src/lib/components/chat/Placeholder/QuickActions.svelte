<script lang="ts" context="module">
	/**
	 * 首页常用功能卡片配置。
	 * - prompt：点击后自动发送给模型的提问
	 * - toolIds：固定工具 ID；attachForecastTool 为 true 时再按名称匹配「嘉兴预报结论查询」
	 * - skillIds：预留字段，后续用于点击时自动勾选对应技能
	 * - disabled：暂未开放的功能，卡片保持原色但不可点击，悬停提示「功能暂未开放」
	 */
	export type QuickAction = {
		id: string;
		title: string;
		description: string;
		prompt: string;
		icon: 'bolt' | 'calendar' | 'document' | 'chart' | 'map' | 'book';
		toolIds?: string[];
		skillIds?: string[];
		attachForecastTool?: boolean;
		disabled?: boolean;
	};

	export const QUICK_ACTION_DISABLED_HINT = '功能暂未开放';

	export const JX_FORECAST_TOOL_HINTS = [
		'嘉兴预报结论查询',
		'query_jx_forecast',
		'预报结论查询'
	];

	export function matchJxForecastToolIds(
		toolList:
			| Array<{ id?: string; name?: string; meta?: { description?: string } } | null | undefined>
			| null
			| undefined
	): string[] {
		return (toolList ?? [])
			.filter((tool) => {
				const haystack =
					`${tool?.id ?? ''} ${tool?.name ?? ''} ${tool?.meta?.description ?? ''}`.toLowerCase();
				return JX_FORECAST_TOOL_HINTS.some((hint) => haystack.includes(hint.toLowerCase()));
			})
			.map((tool) => tool?.id ?? '')
			.filter((id) => id.length > 0);
	}

	export const QUICK_ACTIONS: QuickAction[] = [
		{
			id: 'nowcast',
			title: '短临预报制作',
			description: '0–3 小时 · 最新结论与预报依据',
			prompt:
				'请调用嘉兴预报结论查询工具，查看最新时次的短临预报。查询嘉兴市、平湖市、海盐县、海宁市、桐乡市、嘉善县的最新短临成稿，同时完整展示发布时次、预报结论原文和预报依据。若工具返回错误，把工具原句完整告诉我。',
			icon: 'bolt',
			attachForecastTool: true
		},
		{
			id: 'short-medium-range',
			title: '短中期预报制作',
			description: '未来 1–10 天 · 最新结论与预报依据',
			prompt:
				'请调用嘉兴预报结论查询工具，查看最新时次的短期预报和中期预报，地区查全部。嘉兴市完整展示发布时次、预报结论原文和预报依据，中期按表格展示；平湖市、海盐县、海宁市、桐乡市、嘉善县只展示工具返回的与嘉兴市的差异，不用展开全文。若工具返回错误，把工具原句完整告诉我。',
			icon: 'calendar',
			attachForecastTool: true
		},
		{
			id: 'township-rainfall',
			title: '分乡镇雨量统计及预报',
			description: '县（市、区）· 乡镇雨量统计与预报',
			prompt:
				'请完成嘉兴市分乡镇雨量统计及预报：按南湖、秀洲、嘉善、平湖、海盐、海宁、桐乡汇总各乡镇（街道）已出现的降水量，给出合计、最大雨强出现的乡镇及时段，并与常年同期对比；再给出未来时段各乡镇降水落区、量级和需要关注的区域。若我未说明统计或预报时段，请先询问起止时间。',
			icon: 'map',
			disabled: true
		},
		{
			id: 'weekly-report',
			title: '天气周报生成',
			description: '上周天气回顾 · 未来一周天气趋势',
			prompt:
				'请生成嘉兴市天气周报：回顾上周天气实况（气温、降水、重要天气过程及影响），展望本周天气趋势，并给出面向政府部门与公众的服务提示。',
			icon: 'document',
			disabled: true
		},
		{
			id: 'monthly-climate',
			title: '月度气候预测报告',
			description: '上月天气回顾 · 本月气候概况',
			prompt:
				'请生成嘉兴市下月气候预测报告：预测月平均气温与降水量及其距平，分析主要影响因素，评估可能出现的阶段性低温、高温、连阴雨或干旱等气候事件，并提出针对农业、能源和城市运行的建议。',
			icon: 'chart',
			disabled: true
		},
		{
			id: 'knowledge-base',
			title: '气象专业知识库',
			description: '气象知识 · 复盘总结 · 学术论文',
			prompt:
				'请介绍一下气象专业知识库的功能，以及可以检索哪些内容。',
			icon: 'book'
		}
	];
</script>

<script lang="ts">
	import Bolt from '$lib/components/icons/Bolt.svelte';
	import Calendar from '$lib/components/icons/Calendar.svelte';
	import DocumentPage from '$lib/components/icons/DocumentPage.svelte';
	import ChartBar from '$lib/components/icons/ChartBar.svelte';
	import Map from '$lib/components/icons/Map.svelte';
	import BookOpen from '$lib/components/icons/BookOpen.svelte';

	export let actions: QuickAction[] = QUICK_ACTIONS;
	export let onSelect: (action: QuickAction) => void = () => {};
	export let className = '';

	const icons = {
		bolt: Bolt,
		calendar: Calendar,
		document: DocumentPage,
		chart: ChartBar,
		map: Map,
		book: BookOpen
	};

	const tones = {
		bolt: {
			rule: 'bg-[#c9892a]',
			icon: 'bg-[#c9892a] text-white',
			num: 'text-[#a56a12]/75 dark:text-jiahe-400/80',
			hover: 'hover:border-[#c9892a]/45 dark:hover:border-jiahe-400/40'
		},
		calendar: {
			rule: 'bg-nanhu-500',
			icon: 'bg-nanhu-600 text-white',
			num: 'text-nanhu-600/75 dark:text-nanhu-300/80',
			hover: 'hover:border-nanhu-400/55 dark:hover:border-nanhu-400/40'
		},
		document: {
			rule: 'bg-[#6d8c96]',
			icon: 'bg-[#5d7e88] text-white',
			num: 'text-[#5d7e88]/80 dark:text-nanhu-200/75',
			hover: 'hover:border-[#6d8c96]/55 dark:hover:border-nanhu-400/35'
		},
		chart: {
			rule: 'bg-[#a88438]',
			icon: 'bg-[#9a7430] text-white',
			num: 'text-[#8a6230]/75 dark:text-jiahe-400/80',
			hover: 'hover:border-[#b08a3a]/50 dark:hover:border-jiahe-400/35'
		},
		map: {
			rule: 'bg-[#3d8ea0]',
			icon: 'bg-[#357f90] text-white',
			num: 'text-[#2f7384]/80 dark:text-nanhu-300/80',
			hover: 'hover:border-[#3d8ea0]/50 dark:hover:border-nanhu-400/35'
		},
		book: {
			rule: 'bg-nanhu-700',
			icon: 'bg-nanhu-800 text-white',
			num: 'text-nanhu-800/70 dark:text-nanhu-200/75',
			hover: 'hover:border-nanhu-600/40 dark:hover:border-nanhu-400/35'
		}
	};
</script>

<div class={className}>
	<div class="mb-2.5 flex items-center gap-3 px-0.5">
		<span class="text-xs font-medium tracking-[0.14em] text-gray-500 dark:text-gray-400">常用功能</span>
		<span class="h-px flex-1 bg-gray-200 dark:bg-gray-700"></span>
	</div>

	<div class="grid grid-cols-2 @md:grid-cols-3 gap-2.5" role="list">
		{#each actions as action, idx (action.id)}
			{@const disabled = action.disabled ?? false}
			<button
				type="button"
				role="listitem"
				aria-disabled={disabled}
				class="group relative flex items-center gap-3 overflow-hidden rounded-lg border border-gray-200 bg-white py-3.5 pl-3.5 pr-3 text-left transition duration-200 dark:border-white/10 dark:bg-gray-900/55 outline-hidden focus-visible:ring-2 focus-visible:ring-nanhu-400/40 {disabled
					? 'cursor-not-allowed'
					: 'hover:bg-gray-50/70 dark:hover:bg-white/[0.04] ' + tones[action.icon].hover}"
				title={disabled ? QUICK_ACTION_DISABLED_HINT : action.prompt}
				on:click={() => {
					if (!disabled) onSelect(action);
				}}
			>
				<span class="absolute inset-x-0 top-0 h-0.5 {tones[action.icon].rule}"></span>
				<span
					class="pointer-events-none absolute right-3 top-2 text-[10px] font-medium tabular-nums tracking-[0.16em] {tones[action.icon].num}"
				>
					{String(idx + 1).padStart(2, '0')}
				</span>
				<div
					class="relative flex size-9 shrink-0 items-center justify-center rounded-md {tones[action.icon].icon}"
				>
					<svelte:component this={icons[action.icon]} className="size-[18px]" strokeWidth="1.75" />
				</div>
				<div class="relative min-w-0 flex flex-1 flex-col">
					<div class="pr-6 text-sm font-medium leading-snug text-gray-800 dark:text-gray-100">
						{action.title}
					</div>
					<div class="mt-0.5 text-xs leading-4 text-gray-500 dark:text-gray-400">
						{action.description}
					</div>
				</div>
			</button>
		{/each}
	</div>
</div>

