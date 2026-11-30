<script lang="ts">
	import dayjs from '$lib/dayjs';
	import duration from 'dayjs/plugin/duration';
	import relativeTime from 'dayjs/plugin/relativeTime';

	dayjs.extend(duration);
	dayjs.extend(relativeTime);

	import { getContext, tick } from 'svelte';
	const i18n = getContext('i18n');

	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import Folder from '$lib/components/icons/Folder.svelte';
	import Pencil from '$lib/components/icons/Pencil.svelte';
	import XMark from '$lib/components/icons/XMark.svelte';

	export let directory: {
		id: string;
		name: string;
		created_at: number;
		updated_at: number;
	};
	export let writeAccess = false;

	export let onNavigate: (id: string) => void = () => {};
	export let onRename: (id: string, name: string) => void = () => {};
	export let onDelete: (id: string) => void = () => {};
	export let onFileDrop: (fileId: string, directoryId: string) => void = () => {};
	export let onDirDrop: (dirId: string, targetDirectoryId: string) => void = () => {};

	const FILE_MOVE_TYPE = 'application/x-kb-file-move';
	const DIR_MOVE_TYPE = 'application/x-kb-dir-move';

	let editing = false;
	let editName = '';
	let editInput: HTMLInputElement;
	let dragOver = false;

	const startRename = async () => {
		editName = directory.name;
		editing = true;
		await tick();
		editInput?.focus();
		editInput?.select();
	};

	const submitRename = () => {
		// Enter and Escape both remove the input, which then fires blur
		if (!editing) return;
		editing = false;

		const name = editName.trim();
		if (!name || name === directory.name) return;
		onRename(directory.id, name);
	};

	const cancelRename = () => {
		editing = false;
	};

	const isMoveDrag = (e: DragEvent) =>
		e.dataTransfer?.types.includes(FILE_MOVE_TYPE) || e.dataTransfer?.types.includes(DIR_MOVE_TYPE);
</script>

<div
	class="group flex items-center w-full px-3 py-2.5 rounded-xl text-left transition-all duration-200 cursor-pointer border
		{dragOver
		? 'bg-emerald-50 dark:bg-emerald-500/10 border-emerald-300/70 dark:border-emerald-500/30'
		: 'border-transparent hover:bg-gray-50 dark:hover:bg-gray-850/60 hover:border-gray-200/60 dark:hover:border-gray-700/40'}"
	role="button"
	tabindex="0"
	draggable={writeAccess && !editing ? 'true' : 'false'}
	on:click={() => {
		if (!editing) onNavigate(directory.id);
	}}
	on:keydown={(e) => {
		if (e.target !== e.currentTarget) return;
		if (e.key === 'Enter' || e.key === ' ') {
			e.preventDefault();
			onNavigate(directory.id);
		}
	}}
	on:dragstart={(e) => {
		e.dataTransfer?.setData(DIR_MOVE_TYPE, JSON.stringify({ dirId: directory.id }));
	}}
	on:dragover={(e) => {
		if (!writeAccess || !isMoveDrag(e)) return;
		e.preventDefault();
		e.stopPropagation();
		dragOver = true;
	}}
	on:dragleave={() => {
		dragOver = false;
	}}
	on:drop={(e) => {
		if (!writeAccess || !isMoveDrag(e)) return;
		e.preventDefault();
		e.stopPropagation();
		dragOver = false;

		const fileRaw = e.dataTransfer?.getData(FILE_MOVE_TYPE);
		if (fileRaw) {
			try {
				const data = JSON.parse(fileRaw);
				if (data.fileId) onFileDrop(data.fileId, directory.id);
			} catch {}
			return;
		}

		const dirRaw = e.dataTransfer?.getData(DIR_MOVE_TYPE);
		if (dirRaw) {
			try {
				const data = JSON.parse(dirRaw);
				if (data.dirId && data.dirId !== directory.id) {
					onDirDrop(data.dirId, directory.id);
				}
			} catch {}
		}
	}}
>
	<div class="flex items-center gap-3 flex-1 min-w-0">
		<div
			class="flex items-center justify-center w-8 h-8 rounded-lg shrink-0 bg-emerald-500/10 dark:bg-emerald-500/15 transition-colors"
		>
			<Folder className="size-4 text-emerald-600 dark:text-emerald-400" />
		</div>

		<div class="flex-1 min-w-0">
			{#if editing}
				<input
					bind:this={editInput}
					bind:value={editName}
					class="w-full text-sm font-medium bg-white dark:bg-gray-900 text-gray-800 dark:text-gray-200 border border-gray-300 dark:border-gray-600 rounded-lg px-2 py-0.5 outline-hidden focus:border-gray-400 dark:focus:border-gray-500"
					type="text"
					maxlength="255"
					aria-label={$i18n.t('Directory name')}
					on:click|stopPropagation
					on:keydown={(e) => {
						// Keep Enter and Space from reaching the row, where they open the directory
						e.stopPropagation();
						if (e.key === 'Enter') submitRename();
						if (e.key === 'Escape') cancelRename();
					}}
					on:blur={submitRename}
				/>
			{:else}
				<div class="text-sm font-medium line-clamp-1 text-gray-800 dark:text-gray-200">
					{directory.name}
				</div>
			{/if}
			{#if directory.updated_at}
				<div class="flex items-center gap-2 mt-0.5 text-xs text-gray-500 dark:text-gray-400">
					<Tooltip content={dayjs(directory.updated_at * 1000).format('LLLL')}>
						<span>{dayjs(directory.updated_at * 1000).fromNow()}</span>
					</Tooltip>
				</div>
			{/if}
		</div>
	</div>

	{#if writeAccess && !editing}
		<div
			class="flex items-center gap-0.5 opacity-0 group-hover:opacity-100 focus-within:opacity-100 transition-opacity ml-2"
		>
			<Tooltip content={$i18n.t('Rename')}>
				<button
					class="p-1.5 rounded-lg hover:bg-gray-200/70 dark:hover:bg-gray-700/70 transition"
					type="button"
					aria-label={$i18n.t('Rename')}
					on:click|stopPropagation={() => {
						startRename();
					}}
				>
					<Pencil className="size-3.5" />
				</button>
			</Tooltip>
			<Tooltip content={$i18n.t('Delete')}>
				<button
					class="p-1.5 rounded-lg hover:bg-red-50 dark:hover:bg-red-500/10 hover:text-red-500 transition"
					type="button"
					aria-label={$i18n.t('Delete')}
					on:click|stopPropagation={() => {
						onDelete(directory.id);
					}}
				>
					<XMark className="size-3.5" />
				</button>
			</Tooltip>
		</div>
	{/if}
</div>
