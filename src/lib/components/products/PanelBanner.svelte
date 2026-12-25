<script lang="ts">
	// 面板顶部的横幅：左深右浅的淡绿渐变 + 标题（右侧可放时间等次要信息），
	// 与企业微信推送卡片（sz_tools/radar_push/app/card_render.py）的横幅视觉保持一致。
	export let title: string;
	export let meta: string = '';
</script>

<div
	class="flex items-center justify-between gap-3 px-4 py-2.5 bg-gradient-to-r from-emerald-300/70 via-emerald-100/40 to-transparent dark:from-emerald-500/25 dark:via-emerald-500/10 dark:to-transparent"
>
	<span class="text-sm font-semibold text-gray-800 dark:text-gray-100 truncate">{title}</span>
	{#if meta}
		<span class="shrink-0 text-xs text-emerald-800/70 dark:text-emerald-200/70 tabular-nums">
			{meta}
		</span>
	{/if}
</div>
