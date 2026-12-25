<script lang="ts">
	// What changed between a saved version of a skill and the current one:
	// name / description first, then one expandable unified diff per file.
	import { getContext, onMount } from 'svelte';

	import Spinner from '$lib/components/common/Spinner.svelte';
	import ChevronRight from '$lib/components/icons/ChevronRight.svelte';
	import XMark from '$lib/components/icons/XMark.svelte';

	const i18n = getContext('i18n');

	type FileDiff = { binary?: boolean; diff?: string; line_endings_only?: boolean };

	export let diff: {
		fromId: string;
		toId: string;
		metadata: Record<string, { before: unknown; after: unknown }>;
		files: { path: string; status: 'added' | 'deleted' | 'modified'; binary: boolean }[];
	};
	export let loadFileDiff: (path: string) => Promise<FileDiff>;
	export let onClose: () => void = () => {};

	let openPath: string | null = null;
	let results: Record<string, FileDiff & { loading?: boolean; error?: string }> = {};

	let statusLabels: Record<string, string>;
	$: statusLabels = {
		added: $i18n.t('Added'),
		deleted: $i18n.t('Removed'),
		modified: $i18n.t('Modified')
	};
	let fieldLabels: Record<string, string>;
	$: fieldLabels = {
		name: $i18n.t('Name'),
		description: $i18n.t('Description'),
		meta: $i18n.t('Tags')
	};

	const display = (value: unknown): string => {
		if (value == null) return '';
		if (typeof value === 'string') return value;
		// `meta` only carries tags.
		const tags = (value as { tags?: unknown[] }).tags;
		return Array.isArray(tags) ? tags.join(', ') : JSON.stringify(value);
	};

	$: metadata = Object.entries(diff.metadata)
		.map(([key, value]) => ({ key, before: display(value.before), after: display(value.after) }))
		.filter((change) => change.before !== change.after);

	const lineClass = (line: string) => {
		if (line.startsWith('+++') || line.startsWith('---')) return 'text-gray-400';
		if (line.startsWith('@@')) return 'text-blue-600 dark:text-blue-400 bg-blue-50/60 dark:bg-blue-950/30';
		if (line.startsWith('+')) return 'text-green-800 dark:text-green-300 bg-green-50 dark:bg-green-950/30';
		if (line.startsWith('-')) return 'text-red-800 dark:text-red-300 bg-red-50 dark:bg-red-950/30';
		return 'text-gray-600 dark:text-gray-400';
	};

	const loadFile = async (path: string) => {
		const current = results[path];
		if (current?.loading || (current && !current.error)) return;
		results = { ...results, [path]: { loading: true } };
		try {
			results = { ...results, [path]: await loadFileDiff(path) };
		} catch (error) {
			results = {
				...results,
				[path]: { error: error instanceof Error ? error.message : String(error) }
			};
		}
	};

	const toggleFile = (path: string) => {
		openPath = openPath === path ? null : path;
		if (openPath) loadFile(path);
	};

	onMount(() => {
		if (diff.files.length) toggleFile(diff.files[0].path);
	});
</script>

<section class="flex flex-col h-full min-h-0" aria-label={$i18n.t('Compare with current version')}>
	<div
		class="flex items-center justify-between gap-3 px-4 py-2 border-b border-gray-100 dark:border-gray-800 bg-gray-50/50 dark:bg-gray-850/50"
	>
		<div class="flex items-center gap-2 min-w-0 text-xs text-gray-500 dark:text-gray-400">
			<span class="font-medium">{$i18n.t('Compare with current version')}</span>
			<span class="font-mono text-[10px] text-gray-400 dark:text-gray-500 truncate">
				{diff.fromId.slice(0, 7)} → {diff.toId.slice(0, 7)}
			</span>
		</div>
		<button
			type="button"
			class="p-1 rounded-lg text-gray-500 hover:text-gray-900 dark:text-gray-400 dark:hover:text-white hover:bg-gray-100 dark:hover:bg-gray-800 transition"
			aria-label={$i18n.t('Close')}
			on:click={onClose}
		>
			<XMark className="size-4" />
		</button>
	</div>

	<div class="flex-1 min-h-0 overflow-y-auto text-xs">
		{#each metadata as change (change.key)}
			<div class="border-b border-gray-100 dark:border-gray-800">
				<div class="px-4 py-1.5 font-medium text-gray-600 dark:text-gray-300">
					{fieldLabels[change.key] ?? change.key}
				</div>
				<div class="grid grid-cols-2">
					<div
						class="min-w-0 whitespace-pre-wrap break-words px-4 py-2 bg-red-50 text-red-800 dark:bg-red-950/30 dark:text-red-200"
					>
						{change.before || '—'}
					</div>
					<div
						class="min-w-0 whitespace-pre-wrap break-words px-4 py-2 bg-green-50 text-green-800 dark:bg-green-950/30 dark:text-green-200"
					>
						{change.after || '—'}
					</div>
				</div>
			</div>
		{/each}

		{#each diff.files as file (file.path)}
			<div class="border-b border-gray-100 dark:border-gray-800">
				<button
					type="button"
					class="flex w-full items-center gap-2 px-4 py-2 text-left hover:bg-gray-50 dark:hover:bg-gray-850/60 transition"
					aria-expanded={openPath === file.path}
					on:click={() => toggleFile(file.path)}
				>
					<ChevronRight
						className="size-3 shrink-0 text-gray-400 transition-transform {openPath === file.path
							? 'rotate-90'
							: ''}"
						strokeWidth="2.5"
					/>
					<span class="min-w-0 flex-1 truncate font-mono" title={file.path}>{file.path}</span>
					<span
						class="shrink-0 rounded-md px-1.5 py-0.5 text-[10px] font-medium {file.status ===
						'added'
							? 'bg-green-50 text-green-700 dark:bg-green-950/40 dark:text-green-400'
							: file.status === 'deleted'
								? 'bg-red-50 text-red-700 dark:bg-red-950/40 dark:text-red-400'
								: 'bg-gray-100 text-gray-500 dark:bg-gray-800 dark:text-gray-400'}"
					>
						{statusLabels[file.status]}
					</span>
				</button>

				{#if openPath === file.path}
					{@const result = results[file.path]}
					{#if !result || result.loading}
						<div class="flex items-center gap-2 px-4 py-3 text-gray-500">
							<Spinner className="size-3" />
							{$i18n.t('Loading...')}
						</div>
					{:else if result.error}
						<div class="px-4 py-3 text-red-500" role="alert">
							{result.error}
							<button type="button" class="ml-2 underline" on:click={() => loadFile(file.path)}>
								{$i18n.t('Retry')}
							</button>
						</div>
					{:else if result.binary}
						<div class="px-4 py-3 text-gray-500">
							{$i18n.t('Binary file; its content cannot be compared.')}
						</div>
					{:else if result.diff}
						<div class="overflow-x-auto pb-1 font-mono leading-relaxed">
							{#each result.diff.split('\n') as line}
								<div class="min-w-full w-max whitespace-pre px-4 {lineClass(line)}">{line || ' '}</div>
							{/each}
						</div>
					{:else}
						<div class="px-4 py-3 text-gray-500">
							{result.line_endings_only
								? $i18n.t('Only line endings changed.')
								: $i18n.t('No text differences.')}
						</div>
					{/if}
				{/if}
			</div>
		{/each}

		{#if !metadata.length && !diff.files.length}
			<div class="px-4 py-6 text-center text-gray-500">{$i18n.t('No differences.')}</div>
		{/if}
	</div>
</section>
