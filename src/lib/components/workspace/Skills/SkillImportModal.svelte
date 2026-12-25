<script lang="ts">
	// Import skills into a category. The picked files (.skill / .zip / .json /
	// .md, a folder, or packages downloaded from a URL) are previewed first; the
	// user then decides per skill whether to create, replace or skip it.
	import { getContext } from 'svelte';
	import { toast } from 'svelte-sonner';

	import { importSkillBundles, loadSkillByUrl, skillError } from '$lib/apis/skills';
	import { formatFileSize } from '$lib/utils';

	import Modal from '$lib/components/common/Modal.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import ChevronDown from '$lib/components/icons/ChevronDown.svelte';
	import XMark from '$lib/components/icons/XMark.svelte';

	const i18n = getContext('i18n');

	export let show = false;
	/** What to import. Empty with `fromUrl` set: ask for a URL first. */
	export let files: File[] = [];
	export let fromUrl = false;
	export let categoryId: string;
	export let onImported: () => Promise<void> | void = () => {};

	let loading = false;
	let error = '';
	let items: any[] = [];
	let results: any[] = [];
	let url = '';

	// The files being previewed; replaced by a download when importing from a URL.
	let bundle: File[] = [];
	let openedFiles: File[] | null = null;

	$: selectedCount = items.filter((item) => item.action !== 'skip').length;
	$: askForUrl = fromUrl && !bundle.length;

	$: if (show && files !== openedFiles) {
		openedFiles = files;
		reset();
		if (files.length) {
			bundle = files;
			preview();
		}
	}
	$: if (!show) {
		openedFiles = null;
	}

	const reset = () => {
		bundle = [];
		items = [];
		results = [];
		error = '';
		url = '';
		loading = false;
	};

	const preview = async () => {
		const previewed = bundle;
		loading = true;
		error = '';
		results = [];
		items = [];
		try {
			const previewItems = await importSkillBundles(localStorage.token, previewed);
			if (bundle !== previewed) return;
			items = previewItems.map((item: any) => ({
				...item,
				originalId: item.id,
				action: item.id_taken || item.name_taken ? 'skip' : 'create'
			}));
		} catch (err) {
			if (bundle === previewed) error = skillError(err);
		} finally {
			if (bundle === previewed) loading = false;
		}
	};

	const loadUrl = async () => {
		if (loading || !url.trim()) return;
		loading = true;
		error = '';
		try {
			const packages = await loadSkillByUrl(localStorage.token, url.trim());
			bundle = [new File([JSON.stringify(packages)], 'skills.json', { type: 'application/json' })];
			await preview();
		} catch (err) {
			error = skillError(err);
			loading = false;
		}
	};

	const save = async () => {
		if (loading || !selectedCount) return;
		const imported = bundle;
		loading = true;
		try {
			const importResults: any[] = await importSkillBundles(
				localStorage.token,
				imported,
				items.map(({ action, id, name, expected_version_id }) => ({
					action,
					id,
					name,
					expected_version_id
				})),
				categoryId
			);
			// The modal may have been reopened with other files in the meantime.
			if (bundle === imported) {
				// A skill saved by an earlier attempt keeps showing as saved.
				results = importResults.map((result, index) =>
					results[index]?.status === 'saved' ? results[index] : result
				);
				results.forEach((result, index) => {
					if (result.status === 'saved') items[index].action = 'skip';
				});
				items = items;
			}
			if (importResults.some((result) => result.status === 'saved')) await onImported();
		} catch (err) {
			toast.error(skillError(err));
		} finally {
			if (bundle === imported) loading = false;
		}
	};
</script>

<Modal size="md" bind:show>
	<div class="flex max-h-[calc(100dvh-3rem)] flex-col dark:text-gray-200">
		<div class="flex shrink-0 justify-between items-center dark:text-gray-300 px-5 pt-4 pb-1">
			<div class="text-lg font-semibold">{$i18n.t('Import Skills')}</div>
			<button
				class="p-1 rounded-lg hover:bg-gray-100 dark:hover:bg-gray-800 transition"
				aria-label={$i18n.t('Close')}
				on:click={() => {
					show = false;
				}}
			>
				<XMark className={'size-5'} />
			</button>
		</div>

		<div class="shrink-0 px-5 pb-3 text-xs text-gray-500 dark:text-gray-400">
			{$i18n.t(
				'New skills are added to this category. Replacing a skill saves a new version of it and keeps it in its own category.'
			)}
		</div>

		{#if askForUrl}
			<form class="flex flex-col w-full px-5 pb-5" on:submit|preventDefault={loadUrl}>
				<div
					class="flex items-center w-full border border-gray-200 dark:border-gray-700 rounded-lg px-3 py-2 focus-within:border-gray-400 dark:focus-within:border-gray-500 transition"
				>
					<svg
						xmlns="http://www.w3.org/2000/svg"
						viewBox="0 0 20 20"
						fill="currentColor"
						class="size-4 text-gray-400 dark:text-gray-500 shrink-0 mr-2"
					>
						<path
							d="M12.232 4.232a2.5 2.5 0 0 1 3.536 3.536l-1.225 1.224a.75.75 0 0 0 1.061 1.06l1.224-1.224a4 4 0 0 0-5.656-5.656l-3 3a4 4 0 0 0 .225 5.865.75.75 0 0 0 .977-1.138 2.5 2.5 0 0 1-.142-3.667l3-3Z"
						/>
						<path
							d="M11.603 7.963a.75.75 0 0 0-.977 1.138 2.5 2.5 0 0 1 .142 3.667l-3 3a2.5 2.5 0 0 1-3.536-3.536l1.225-1.224a.75.75 0 0 0-1.061-1.06l-1.224 1.224a4 4 0 1 0 5.656 5.656l3-3a4 4 0 0 0-.225-5.865Z"
						/>
					</svg>
					<input
						class="w-full text-sm bg-transparent outline-hidden placeholder:text-gray-400 dark:placeholder:text-gray-500"
						type="url"
						bind:value={url}
						placeholder={$i18n.t('Enter the URL to import')}
						aria-label={$i18n.t('URL')}
						required
					/>
				</div>
				<div class="mt-2 text-xs text-gray-400 dark:text-gray-500">
					{$i18n.t(
						'A link to a .skill / .zip / SKILL.md file, or to a GitHub repository or one of its folders.'
					)}
				</div>

				{#if error}
					<div class="mt-2 text-xs text-red-600 dark:text-red-400" role="alert">{error}</div>
				{/if}

				<div class="flex justify-end pt-4">
					<button
						class="px-4 py-1.5 text-sm font-medium bg-black hover:bg-gray-900 text-white dark:bg-white dark:text-black dark:hover:bg-gray-100 transition rounded-lg flex items-center gap-2 disabled:opacity-60 disabled:cursor-not-allowed"
						type="submit"
						disabled={loading}
					>
						{$i18n.t('Load')}
						{#if loading}
							<Spinner className="size-4" />
						{/if}
					</button>
				</div>
			</form>
		{:else}
			<div class="min-h-0 overflow-y-auto overscroll-contain px-5" aria-busy={loading}>
				{#if loading && !items.length}
					<div class="flex items-center justify-center gap-2 py-10 text-xs text-gray-500">
						<Spinner className="size-4" />
						{$i18n.t('Loading...')}
					</div>
				{:else if error}
					<div class="py-6 text-center">
						<div class="text-xs text-red-600 dark:text-red-400" role="alert">{error}</div>
						<button
							type="button"
							class="mt-3 rounded-lg px-2.5 py-1.5 text-xs hover:bg-gray-100 dark:hover:bg-gray-800 transition"
							on:click={preview}
						>
							{$i18n.t('Retry')}
						</button>
					</div>
				{:else if !items.length}
					<div class="py-10 text-center text-xs text-gray-500">{$i18n.t('No skills found')}</div>
				{:else}
					<div class="divide-y divide-gray-100 dark:divide-gray-800">
						{#each items as item, index}
							{@const saved = results[index]?.status === 'saved'}
							<div class="py-3 first:pt-0">
								<div class="flex items-start gap-3">
									<div class="min-w-0 flex-1 space-y-1">
										<input
											aria-label={$i18n.t('Skill Name')}
											class="w-full min-w-0 rounded-md bg-transparent px-1.5 py-1 text-sm font-medium outline-hidden transition hover:bg-gray-50 focus:bg-gray-50 dark:hover:bg-gray-850 dark:focus:bg-gray-850 disabled:opacity-60"
											bind:value={item.name}
											disabled={loading || saved || item.action === 'replace'}
										/>
										<label
											class="flex min-w-0 items-center gap-2 px-1.5 text-xs text-gray-500 dark:text-gray-400"
										>
											<span class="shrink-0">ID</span>
											<input
												aria-label={$i18n.t('Skill ID')}
												class="min-w-0 flex-1 rounded bg-transparent py-0.5 font-mono outline-hidden hover:bg-gray-50 focus:bg-gray-50 dark:hover:bg-gray-850 dark:focus:bg-gray-850 disabled:opacity-60"
												bind:value={item.id}
												disabled={loading || saved || item.action === 'replace'}
											/>
										</label>
									</div>
									<select
										aria-label={$i18n.t('Import action')}
										class="h-8 w-28 shrink-0 rounded-lg border border-gray-200 bg-gray-50 px-2 text-xs outline-hidden disabled:opacity-60 dark:border-gray-700 dark:bg-gray-850"
										bind:value={item.action}
										on:change={() => {
											if (item.action === 'replace') {
												item.id = item.originalId;
											}
										}}
										disabled={loading || saved}
									>
										<option value="create">{$i18n.t('Create')}</option>
										{#if item.can_replace}
											<option value="replace">{$i18n.t('Replace')}</option>
										{/if}
										<option value="skip">{$i18n.t('Skip')}</option>
									</select>
								</div>

								{#if (item.id_taken || item.name_taken) && item.action === 'create' && !saved}
									<div class="mt-1.5 px-1.5 text-xs text-amber-700 dark:text-amber-400">
										{$i18n.t(
											'A skill with this ID or name already exists. Change both to import it as a new skill.'
										)}
									</div>
								{/if}

								<details class="group mt-1.5 px-1.5 text-xs text-gray-500 dark:text-gray-400">
									<summary
										class="flex w-fit cursor-pointer list-none items-center gap-1 rounded py-0.5 hover:text-gray-900 dark:hover:text-gray-200 [&::-webkit-details-marker]:hidden"
									>
										{$i18n.t('{{count}} file(s)', { count: item.files.length })}
										<ChevronDown className="size-3 transition-transform group-open:rotate-180" />
									</summary>
									<div
										class="mt-1 max-h-32 space-y-1 overflow-y-auto rounded-lg bg-gray-50 p-2 dark:bg-gray-850"
									>
										{#each item.files as file}
											<div class="flex items-start justify-between gap-3">
												<span class="min-w-0 break-all font-mono">{file.path}</span>
												<span class="shrink-0 tabular-nums">{formatFileSize(file.size)}</span>
											</div>
										{/each}
									</div>
								</details>

								{#if results[index]}
									<div
										class="mt-1.5 break-words px-1.5 text-xs {results[index].status === 'error'
											? 'text-red-500'
											: results[index].status === 'saved'
												? 'text-green-600 dark:text-green-400'
												: 'text-gray-500'}"
										role="status"
									>
										{#if results[index].status === 'saved'}
											{$i18n.t('Imported')}
										{:else if results[index].status === 'skipped'}
											{$i18n.t('Skipped')}
										{:else}
											{$i18n.t('Import failed')}: {skillError(results[index].error)}
										{/if}
									</div>
								{/if}
							</div>
						{/each}
					</div>
				{/if}
			</div>

			<div class="flex shrink-0 items-center justify-between gap-3 px-5 py-4">
				<span class="text-xs text-gray-500 dark:text-gray-400" aria-live="polite">
					{$i18n.t('{{count}} selected', { count: selectedCount })}
				</span>
				<button
					type="button"
					class="px-4 py-1.5 text-sm font-medium bg-black hover:bg-gray-900 text-white dark:bg-white dark:text-black dark:hover:bg-gray-100 transition rounded-lg flex items-center gap-2 disabled:opacity-60 disabled:cursor-not-allowed"
					disabled={loading || !selectedCount}
					on:click={save}
				>
					{$i18n.t('Import selected')}
					{#if loading && items.length}
						<Spinner className="size-4" />
					{/if}
				</button>
			</div>
		{/if}
	</div>
</Modal>
