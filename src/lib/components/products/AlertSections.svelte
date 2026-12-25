<script lang="ts">
	import WarningLine from '$lib/components/products/WarningLine.svelte';

	// 推送文案的「▶ 分段」列表，由 ProductBrowser 解析后传入。
	// 各段之间用细分隔线隔开，整体放在调用方的一个框里，读起来是连续的一篇。
	export let sections: {
		title: string;
		lines: string[];
		rows: [string, string][] | null;
	}[] = [];
</script>

{#each sections as section, i}
	<div class={i > 0 ? 'mt-3 pt-3 border-t border-gray-100 dark:border-gray-800/60' : ''}>
		<div class="flex items-center gap-1.5 mb-1.5">
			<span
				class="w-0 h-0 border-y-[5px] border-y-transparent border-l-[7px] border-l-emerald-600 dark:border-l-emerald-400"
			></span>
			<span class="text-sm font-semibold text-emerald-700 dark:text-emerald-300 tracking-wide">
				{section.title}
			</span>
		</div>

		{#if section.rows}
			<div class="grid gap-1.5">
				{#each section.rows as [name, value]}
					<div class="flex gap-2 text-sm">
						<span class="shrink-0 min-w-16 font-medium text-gray-700 dark:text-gray-200">
							{name}
						</span>
						<span class="text-gray-500 dark:text-gray-400 leading-relaxed">{value}</span>
					</div>
				{/each}
			</div>
		{:else}
			{#each section.lines as line}
				{#if line.startsWith('最大')}
					<div
						class="text-[0.9375rem] font-semibold text-emerald-700 dark:text-emerald-300 leading-relaxed py-0.5"
					>
						{line}
					</div>
				{:else}
					<div class="text-sm text-gray-700 dark:text-gray-300 leading-relaxed py-0.5">
						<WarningLine {line} />
					</div>
				{/if}
			{/each}
		{/if}
	</div>
{/each}
