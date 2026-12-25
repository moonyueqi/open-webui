<script lang="ts">
	// The files of a skill: a tree on the left, the selected file on the right.
	// Edits stay in this component as drafts until the editor saves them, either
	// as a complete file list (new skill) or as operations against the loaded
	// version (existing skill).
	import { getContext, onDestroy, tick } from 'svelte';
	import { toast } from 'svelte-sonner';
	import { DropdownMenu } from 'bits-ui';
	import { marked } from 'marked';
	import DOMPurify from 'dompurify';
	import { languages } from '@codemirror/language-data';

	import { flyAndScale } from '$lib/utils/transitions';
	import { formatFileSize } from '$lib/utils';
	import { readDroppedFiles, type DroppedEntry } from '$lib/utils/drop';
	import {
		downloadSkillBlob,
		getSkillFile,
		getSkillFiles,
		skillError,
		type SkillFile,
		type SkillFileOperation,
		type SkillFileSummary
	} from '$lib/apis/skills';

	import CodeEditor from '$lib/components/common/CodeEditor.svelte';
	import ConfirmDialog from '$lib/components/common/ConfirmDialog.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import FilesOverlay from '$lib/components/chat/MessageInput/FilesOverlay.svelte';
	import ArrowUpTray from '$lib/components/icons/ArrowUpTray.svelte';
	import ChevronRight from '$lib/components/icons/ChevronRight.svelte';
	import Document from '$lib/components/icons/Document.svelte';
	import Download from '$lib/components/icons/Download.svelte';
	import EllipsisHorizontal from '$lib/components/icons/EllipsisHorizontal.svelte';
	import Folder from '$lib/components/icons/Folder.svelte';
	import FolderOpen from '$lib/components/icons/FolderOpen.svelte';
	import GarbageBin from '$lib/components/icons/GarbageBin.svelte';
	import Pencil from '$lib/components/icons/Pencil.svelte';
	import Plus from '$lib/components/icons/Plus.svelte';

	const i18n = getContext('i18n');

	const ROOT_FILE = 'SKILL.md';
	const MAX_FILE_BYTES = 10 * 1024 * 1024;
	const IMAGE_FILE = /\.(png|jpe?g|gif|webp|avif|bmp)$/i;
	// Files the operating system or git adds on their own; never part of a skill.
	const CLUTTER = /(^|\/)(\.git\/|\.DS_Store$|Thumbs\.db$|desktop\.ini$)/;

	export let skillId = '';
	/** The skill exists on the server; files are read from `versionId` (current when null). */
	export let remote = false;
	export let versionId: string | null = null;
	/** Bump to reload the files and drop every draft. */
	export let reloadKey = 0;
	/** Files of a skill that is not saved yet (a clone); defaults to an empty SKILL.md. */
	export let initialFiles: SkillFile[] | null = null;
	export let initialContent = '';
	/** The file to show first. */
	export let initialPath = ROOT_FILE;
	export let readOnly = false;
	export let dirty = false;
	export let onContentChange: (path: string, content: string) => void = () => {};

	type Draft = SkillFileSummary & {
		// Where the file is in the loaded version; unset for files added here.
		sourcePath?: string;
		// Text, or base64 for a binary file. Unset until the file is opened or edited.
		content?: string;
		upload?: File;
		changed?: boolean;
	};
	type Row = { name: string; path: string; type: 'file' | 'directory'; depth: number; size: number };

	let files: Draft[] = [];
	// Folders created here that hold no file yet. Only files are saved.
	let emptyFolders: string[] = [];
	let expanded = new Set<string>();
	// Where new files and uploads go: '' or 'folder/'.
	let currentDir = '';

	let selected = initialPath;
	let value = '';
	let loadedValue = '';
	let loadedPath = '';
	let objectUrl = '';
	let loading = false;
	let loadError = '';
	let editorKey = 0;

	let preview = false;
	let previewHtml = '';
	let previewUrls: string[] = [];

	let loadKey = '';
	let requestId = 0;

	let creating: 'file' | 'directory' | null = null;
	let renaming: string | null = null;
	let pathInput = '';
	let pathInputElement: HTMLInputElement;

	let showDeleteConfirm = false;
	let deletePath = '';

	let uploadInput: HTMLInputElement;
	let folderInput: HTMLInputElement;
	let dragging = false;

	const dirOf = (path: string) =>
		path.includes('/') ? path.slice(0, path.lastIndexOf('/') + 1) : '';
	const byteSize = (text: string) => new TextEncoder().encode(text).length;
	const base64Bytes = (content: string) => Uint8Array.from(atob(content), (c) => c.charCodeAt(0));

	const validPath = (path: string) =>
		!!path && !/[\\\x00:]/.test(path) && path.split('/').every((p) => p && p !== '.' && p !== '..');

	const assertPaths = (paths: string[]) => {
		const invalid = paths.find((path) => !validPath(path));
		if (invalid !== undefined) {
			throw new Error($i18n.t('Invalid file path: {{path}}', { path: invalid || '/' }));
		}
		if (new Set(paths).size !== paths.length) {
			throw new Error($i18n.t('A file already exists at this path.'));
		}
		if (paths.some((path) => paths.some((other) => path.startsWith(other + '/')))) {
			throw new Error($i18n.t('A path cannot be both a file and a folder.'));
		}
	};

	$: language = languages.find((l) =>
		l.extensions.includes(selected.split('.').pop()?.toLowerCase() ?? '')
	);
	// Prose files keep the plain textarea the skill editor always had; code gets the code editor.
	$: plainText = /\.(md|markdown|txt)$/i.test(selected) || !selected.includes('.');
	$: lineCount = value ? value.split('\n').length : 1;
	$: selectedFile = files.find((file) => file.path === selected);

	$: rows = (() => {
		const directories = new Map<string, Map<string, Row>>();
		const add = (path: string, type: 'file' | 'directory', size: number) => {
			const parts = path.split('/');
			parts.forEach((name, index) => {
				const parent = parts.slice(0, index).join('/');
				if (!directories.has(parent)) directories.set(parent, new Map());
				const leaf = index === parts.length - 1;
				if (leaf || !directories.get(parent)!.has(name)) {
					directories.get(parent)!.set(name, {
						name,
						path: parent ? `${parent}/${name}` : name,
						type: leaf ? type : 'directory',
						depth: index,
						size: leaf ? size : 0
					});
				}
			});
		};
		emptyFolders.forEach((path) => add(path, 'directory', 0));
		files.forEach((file) => add(file.path, 'file', file.size));

		const result: Row[] = [];
		const append = (parent: string) => {
			const entries = [...(directories.get(parent)?.values() ?? [])].sort((a, b) =>
				a.type !== b.type ? (a.type === 'directory' ? -1 : 1) : a.name.localeCompare(b.name)
			);
			for (const entry of entries) {
				result.push(entry);
				if (entry.type === 'directory' && expanded.has(entry.path)) append(entry.path);
			}
		};
		append('');
		return result;
	})();

	const clearUrls = () => {
		if (objectUrl) URL.revokeObjectURL(objectUrl);
		previewUrls.forEach((url) => URL.revokeObjectURL(url));
		objectUrl = '';
		previewUrls = [];
		previewHtml = '';
	};

	/** Moves what was typed in the editor into the open file's draft. */
	const flush = () => {
		const file = files.find((f) => f.path === loadedPath);
		if (file && !readOnly && value !== loadedValue) {
			file.content = value;
			file.changed = true;
			file.size = byteSize(value);
			files = files;
			loadedValue = value;
			dirty = true;
		}
	};

	$: if (loadedPath && !readOnly && value !== loadedValue) {
		dirty = true;
		onContentChange(loadedPath, value);
	}

	const blobFor = async (file: Draft): Promise<Blob> => {
		if (file.content !== undefined) {
			return new Blob([file.encoding === 'base64' ? base64Bytes(file.content) : file.content]);
		}
		if (file.upload) return file.upload;
		return getSkillFile(localStorage.token, skillId, file.sourcePath || file.path, versionId);
	};

	const expandParents = (path: string) => {
		const parts = path.split('/');
		for (let index = 1; index < parts.length; index++) {
			expanded.add(parts.slice(0, index).join('/'));
		}
		expanded = expanded;
	};

	const open = async (path: string) => {
		flush();
		clearUrls();
		preview = false;
		selected = path;
		loadedPath = '';
		value = '';
		loadedValue = '';
		loadError = '';

		const request = ++requestId;
		const file = files.find((f) => f.path === path);
		if (!file) {
			loading = false;
			return;
		}
		expandParents(path);
		currentDir = dirOf(path);

		loading = true;
		try {
			const blob = await blobFor(file);
			if (request !== requestId) return;
			if (file.encoding === 'base64') {
				objectUrl = URL.createObjectURL(blob);
			} else {
				const text = await blob.text();
				if (request !== requestId) return;
				file.content = text;
				value = text;
				loadedValue = text;
				loadedPath = path;
				editorKey += 1;
			}
		} catch (error) {
			if (request === requestId) loadError = skillError(error);
		} finally {
			if (request === requestId) loading = false;
		}
	};

	const load = async () => {
		const key = loadKey;
		++requestId;
		clearUrls();
		creating = null;
		renaming = null;
		loadedPath = '';
		value = '';
		loadedValue = '';
		files = [];
		emptyFolders = [];
		dirty = false;
		loadError = '';
		loading = true;

		try {
			if (remote) {
				const result = await getSkillFiles(localStorage.token, skillId, versionId);
				if (key !== loadKey) return;
				files = result.files.map((file) => ({ ...file, sourcePath: file.path }));
			} else {
				files = (initialFiles ?? [{ path: ROOT_FILE, content: initialContent }]).map((file) => ({
					...file,
					size:
						file.encoding === 'base64'
							? base64Bytes(file.content).length
							: byteSize(file.content),
					changed: true
				}));
			}
			currentDir = '';
			expanded = new Set();
			files.forEach((file) => expandParents(file.path));
			// Stay on the same file across a save or a version switch when it still exists.
			await open(files.some((f) => f.path === selected) ? selected : ROOT_FILE);
		} catch (error) {
			if (key === loadKey) {
				loadError = skillError(error);
				loading = false;
			}
		}
	};

	$: nextLoadKey = `${remote ? skillId : 'new'}:${versionId}:${reloadKey}`;
	$: if (nextLoadKey !== loadKey) {
		loadKey = nextLoadKey;
		load();
	}

	const toggleFolder = (path: string) => {
		if (expanded.has(path)) {
			expanded.delete(path);
			currentDir = dirOf(path);
		} else {
			expanded.add(path);
			currentDir = path + '/';
		}
		expanded = expanded;
	};

	const startCreate = async (type: 'file' | 'directory') => {
		if (readOnly) return;
		renaming = null;
		creating = type;
		pathInput = currentDir;
		await tick();
		pathInputElement?.focus();
	};

	const startRename = async (path: string) => {
		if (readOnly || path === ROOT_FILE) return;
		creating = null;
		renaming = path;
		pathInput = path;
		await tick();
		pathInputElement?.focus();
		pathInputElement?.setSelectionRange(dirOf(path).length, path.length);
	};

	const cancelPathInput = () => {
		creating = null;
		renaming = null;
		pathInput = '';
	};

	const submitCreate = () => {
		const type = creating;
		const path = pathInput.trim().replace(/\/+$/, '');
		cancelPathInput();
		if (!type || readOnly || !path || path + '/' === currentDir) return;

		try {
			assertPaths([...files.map((file) => file.path), path]);
			if (emptyFolders.some((folder) => folder === path || folder.startsWith(path + '/'))) {
				throw new Error($i18n.t('A file already exists at this path.'));
			}
			expandParents(path);
			if (type === 'directory') {
				emptyFolders = [...emptyFolders, path];
				expanded.add(path);
				expanded = expanded;
				currentDir = path + '/';
			} else {
				// The file now gives its folders a reason to exist.
				emptyFolders = emptyFolders.filter((folder) => !path.startsWith(folder + '/'));
				files = [...files, { path, content: '', size: 0, changed: true }];
				dirty = true;
				open(path);
			}
		} catch (error) {
			toast.error(skillError(error));
		}
	};

	/** Renames or moves a file or a folder; `destination` is its full new path. */
	const move = (path: string, destination: string) => {
		if (readOnly || path === ROOT_FILE || destination === path) return;
		flush();
		const within = (p: string) => p === path || p.startsWith(path + '/');
		const moved = (p: string) => (within(p) ? destination + p.slice(path.length) : p);

		try {
			if (!validPath(destination)) {
				throw new Error($i18n.t('Invalid file path: {{path}}', { path: destination || '/' }));
			}
			if (destination.startsWith(path + '/')) {
				throw new Error($i18n.t('A folder cannot be moved into itself.'));
			}
			const next = files.map((file) => ({ ...file, path: moved(file.path) }));
			assertPaths(next.map((file) => file.path));

			files = next;
			emptyFolders = emptyFolders.map(moved);
			expanded = new Set([...expanded].map(moved));
			expandParents(destination);
			if (within(currentDir.slice(0, -1))) currentDir = moved(currentDir.slice(0, -1)) + '/';
			if (within(selected)) {
				selected = moved(selected);
				if (loadedPath) loadedPath = selected;
			}
			dirty = true;
		} catch (error) {
			toast.error(skillError(error));
		}
	};

	const submitRename = () => {
		const path = renaming;
		const destination = pathInput.trim().replace(/\/+$/, '');
		cancelPathInput();
		if (path && destination) move(path, destination);
	};

	const remove = (path: string) => {
		if (readOnly || path === ROOT_FILE) return;
		flush();
		const within = (p: string) => p === path || p.startsWith(path + '/');
		files = files.filter((file) => !within(file.path));
		emptyFolders = emptyFolders.filter((folder) => !within(folder));
		expanded = new Set([...expanded].filter((folder) => !within(folder)));
		if (within(currentDir.slice(0, -1))) currentDir = dirOf(path);
		dirty = true;
		if (!files.some((file) => file.path === selected)) open(ROOT_FILE);
	};

	/** Adds files at their paths below the current folder, replacing files already there. */
	const upload = async (entries: DroppedEntry[]) => {
		if (readOnly) return;
		flush();
		try {
			const drafts: Draft[] = [];
			for (const { path: relativePath, file } of entries) {
				if (!file || CLUTTER.test(relativePath)) continue;
				if (file.size > MAX_FILE_BYTES) {
					throw new Error($i18n.t('{{name}} is larger than 10 MB.', { name: file.name }));
				}
				const path = currentDir + relativePath;
				let text: string | undefined;
				try {
					text = new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer());
					if (text.includes('\0')) text = undefined;
				} catch {
					text = undefined;
				}
				if (path === ROOT_FILE && text === undefined) {
					throw new Error($i18n.t('SKILL.md must be a UTF-8 text file.'));
				}
				drafts.push({
					path,
					size: file.size,
					upload: file,
					content: text,
					encoding: text === undefined ? 'base64' : undefined,
					changed: true
				});
			}
			if (!drafts.length) return;

			const uploaded = new Map(drafts.map((draft) => [draft.path, draft]));
			const next = [
				// A file uploaded over an existing one stays the same file, with new content.
				...files.map((file) =>
					uploaded.has(file.path)
						? { ...uploaded.get(file.path)!, sourcePath: file.sourcePath }
						: file
				),
				...drafts.filter((draft) => !files.some((file) => file.path === draft.path))
			];
			assertPaths(next.map((file) => file.path));

			files = next;
			emptyFolders = emptyFolders.filter(
				(folder) => !next.some((file) => file.path.startsWith(folder + '/'))
			);
			drafts.forEach((draft) => expandParents(draft.path));
			dirty = true;
			// The open file may be one that was just replaced.
			if (uploaded.has(selected)) {
				loadedPath = '';
				await open(selected);
			}
		} catch (error) {
			toast.error(skillError(error));
		}
	};

	const fromInput = (list: FileList | null): DroppedEntry[] =>
		Array.from(list ?? []).map((file) => ({ path: file.webkitRelativePath || file.name, file }));

	const isFileDrag = (event: DragEvent) =>
		!readOnly && (event.dataTransfer?.types.includes('Files') ?? false);

	const onDragOver = (event: DragEvent) => {
		if (!isFileDrag(event)) return;
		// Capture phase, so the editor does not insert the dropped file's text instead.
		event.preventDefault();
		event.stopPropagation();
		if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy';
		dragging = true;
	};

	const onDragLeave = (event: DragEvent) => {
		if (!(event.currentTarget as HTMLElement).contains(event.relatedTarget as Node)) {
			dragging = false;
		}
	};

	const onDrop = async (event: DragEvent) => {
		dragging = false;
		if (!isFileDrag(event) || !event.dataTransfer) return;
		event.preventDefault();
		event.stopPropagation();
		try {
			await upload(await readDroppedFiles(event.dataTransfer));
		} catch (error) {
			toast.error(skillError(error));
		}
	};

	const download = async (path: string) => {
		flush();
		const file = files.find((f) => f.path === path);
		if (!file) return;
		try {
			downloadSkillBlob(await blobFor(file), path.split('/').pop() || 'file');
		} catch (error) {
			toast.error(skillError(error));
		}
	};

	/** Path of a relative link or image inside the skill, or null for anything else. */
	const resolveRelative = (href: string, base: string) => {
		if (/^[a-z][a-z0-9+.-]*:/i.test(href) || href.startsWith('/') || href.startsWith('#')) {
			return null;
		}
		const parts = base.split('/').slice(0, -1);
		let decoded: string;
		try {
			decoded = decodeURIComponent(href.split(/[?#]/)[0]);
		} catch {
			return null;
		}
		for (const part of decoded.split('/')) {
			if (part === '..') {
				if (!parts.length) return null;
				parts.pop();
			} else if (part && part !== '.') {
				parts.push(part);
			}
		}
		return parts.join('/');
	};

	const renderPreview = async () => {
		flush();
		const request = requestId;
		const html = DOMPurify.sanitize(await marked.parse(value));
		const document = new DOMParser().parseFromString(html, 'text/html');

		// Images and links that point at other files of the skill work in the preview.
		for (const image of Array.from(document.querySelectorAll('img'))) {
			const path = resolveRelative(image.getAttribute('src') || '', selected);
			if (path === null) continue;
			image.removeAttribute('src');
			const file = files.find((f) => f.path === path);
			if (file && IMAGE_FILE.test(file.path)) {
				const url = URL.createObjectURL(await blobFor(file));
				if (request !== requestId) {
					URL.revokeObjectURL(url);
					return;
				}
				previewUrls.push(url);
				image.src = url;
			}
		}
		for (const link of Array.from(document.querySelectorAll('a'))) {
			const href = link.getAttribute('href') || '';
			const path = resolveRelative(href, selected);
			if (path) {
				link.dataset.skillPath = path;
				link.setAttribute('href', '#');
			} else if (/^https?:\/\//i.test(href)) {
				link.target = '_blank';
				link.rel = 'noopener noreferrer';
			} else {
				link.removeAttribute('href');
			}
		}
		if (request === requestId) previewHtml = document.body.innerHTML;
	};

	const onPreviewClick = (event: MouseEvent) => {
		const link = (event.target as Element).closest('a[data-skill-path]') as HTMLAnchorElement;
		if (!link) return;
		event.preventDefault();
		const path = link.dataset.skillPath!;
		if (files.some((file) => file.path === path)) open(path);
		else toast.error($i18n.t('File not found.'));
	};

	const encoded = async (file: Draft): Promise<SkillFile> => {
		const blob = await blobFor(file);
		if (file.encoding !== 'base64') {
			return { path: file.path, content: file.content ?? (await blob.text()) };
		}
		const content = await new Promise<string>((resolve, reject) => {
			const reader = new FileReader();
			reader.onload = () => resolve(String(reader.result).split(',')[1] ?? '');
			reader.onerror = () => reject(reader.error);
			reader.readAsDataURL(blob);
		});
		return { path: file.path, content, encoding: 'base64' };
	};

	/** Every file with its content, for creating a skill. */
	export const getFiles = async (): Promise<SkillFile[]> => {
		flush();
		return Promise.all(files.map(encoded));
	};

	/** What has to change in the loaded version to match the drafts. */
	export const getOperations = async (): Promise<SkillFileOperation[]> => {
		flush();
		const baseline: SkillFileSummary[] = remote
			? (await getSkillFiles(localStorage.token, skillId, versionId)).files
			: [];
		const paths = new Set(files.map((file) => file.path));

		// Deletions first: a path freed here may be reused by a file below.
		const operations: SkillFileOperation[] = baseline
			.filter((file) => !paths.has(file.path))
			.map((file) => ({ op: 'delete', path: file.path }));
		for (const file of files) {
			if (file.changed || file.sourcePath !== file.path) {
				operations.push({ op: 'put', ...(await encoded(file)) });
			}
		}
		return operations;
	};

	onDestroy(() => {
		++requestId;
		clearUrls();
	});
</script>

<ConfirmDialog
	bind:show={showDeleteConfirm}
	title={$i18n.t('Delete this file or folder?')}
	on:confirm={() => {
		remove(deletePath);
	}}
>
	<div class="text-sm text-gray-500 break-all">
		{$i18n.t('This will delete')} <span class="font-medium font-mono">{deletePath}</span>.
	</div>
</ConfirmDialog>

<input
	type="file"
	multiple
	hidden
	bind:this={uploadInput}
	on:change={() => {
		upload(fromInput(uploadInput.files));
		uploadInput.value = '';
	}}
/>
<input
	type="file"
	multiple
	webkitdirectory
	hidden
	bind:this={folderInput}
	on:change={() => {
		upload(fromInput(folderInput.files));
		folderInput.value = '';
	}}
/>

<div
	class="relative flex flex-col md:flex-row h-full min-h-0"
	role="region"
	aria-label={$i18n.t('Skill Files')}
	on:dragover|capture={onDragOver}
	on:dragleave={onDragLeave}
	on:drop|capture={onDrop}
>
	<FilesOverlay show={dragging} />

	<!-- File tree -->
	<div
		class="flex flex-col shrink-0 md:w-60 max-h-48 md:max-h-none min-h-0 border-b md:border-b-0 md:border-r border-gray-100 dark:border-gray-800"
	>
		<div
			class="flex items-center justify-between gap-2 px-3 py-2 border-b border-gray-100 dark:border-gray-800 bg-gray-50/50 dark:bg-gray-850/50"
		>
			<div class="flex items-center gap-2 min-w-0">
				<Folder className="size-4 shrink-0 text-gray-400 dark:text-gray-500" />
				<span class="text-xs font-medium text-gray-500 dark:text-gray-400 truncate">
					{$i18n.t('Files')}
				</span>
				<span class="text-[10px] text-gray-400 dark:text-gray-500 font-mono tabular-nums">
					{files.length}
				</span>
			</div>

			{#if !readOnly}
				<div class="flex items-center shrink-0 text-gray-400 dark:text-gray-500">
					<Tooltip content={$i18n.t('New File')}>
						<button
							type="button"
							class="p-1 rounded-lg hover:text-gray-900 dark:hover:text-white hover:bg-gray-100 dark:hover:bg-gray-800 transition"
							aria-label={$i18n.t('New File')}
							on:click={() => startCreate('file')}
						>
							<Plus className="size-3.5" strokeWidth="2" />
						</button>
					</Tooltip>
					<Tooltip content={$i18n.t('Add folder')}>
						<button
							type="button"
							class="p-1 rounded-lg hover:text-gray-900 dark:hover:text-white hover:bg-gray-100 dark:hover:bg-gray-800 transition"
							aria-label={$i18n.t('Add folder')}
							on:click={() => startCreate('directory')}
						>
							<svg
								xmlns="http://www.w3.org/2000/svg"
								fill="none"
								viewBox="0 0 24 24"
								stroke-width="1.5"
								stroke="currentColor"
								class="size-3.5"
							>
								<path
									stroke-linecap="round"
									stroke-linejoin="round"
									d="M12 10.5v6m3-3H9m4.06-7.19-2.12-2.12a1.5 1.5 0 0 0-1.061-.44H4.5A2.25 2.25 0 0 0 2.25 6v12a2.25 2.25 0 0 0 2.25 2.25h15A2.25 2.25 0 0 0 21.75 18V9a2.25 2.25 0 0 0-2.25-2.25h-5.379a1.5 1.5 0 0 1-1.06-.44Z"
								/>
							</svg>
						</button>
					</Tooltip>
					<Tooltip content={$i18n.t('Upload Files')}>
						<button
							type="button"
							class="p-1 rounded-lg hover:text-gray-900 dark:hover:text-white hover:bg-gray-100 dark:hover:bg-gray-800 transition"
							aria-label={$i18n.t('Upload Files')}
							on:click={() => uploadInput.click()}
						>
							<ArrowUpTray className="size-3.5" />
						</button>
					</Tooltip>
					<Tooltip content={$i18n.t('Upload Folder')}>
						<button
							type="button"
							class="p-1 rounded-lg hover:text-gray-900 dark:hover:text-white hover:bg-gray-100 dark:hover:bg-gray-800 transition"
							aria-label={$i18n.t('Upload Folder')}
							on:click={() => folderInput.click()}
						>
							<FolderOpen className="size-3.5" />
						</button>
					</Tooltip>
				</div>
			{/if}
		</div>

		<div class="flex-1 min-h-0 overflow-y-auto py-1">
			{#if creating}
				<div class="flex items-center gap-2 px-3 py-1">
					{#if creating === 'directory'}
						<Folder className="size-4 shrink-0 text-blue-400 dark:text-blue-300" />
					{:else}
						<Document className="size-4 shrink-0 text-gray-400" />
					{/if}
					<input
						bind:this={pathInputElement}
						bind:value={pathInput}
						class="min-w-0 flex-1 text-xs font-mono bg-gray-50 dark:bg-gray-800/50 border border-gray-200 dark:border-gray-700 outline-hidden rounded-md px-1.5 py-0.5 focus:border-blue-400 dark:focus:border-blue-500"
						placeholder={creating === 'file'
							? $i18n.t('e.g. scripts/run.py')
							: $i18n.t('e.g. references')}
						aria-label={creating === 'file' ? $i18n.t('File name') : $i18n.t('Folder name')}
						on:keydown={(event) => {
							if (event.key === 'Enter') {
								event.preventDefault();
								submitCreate();
							} else if (event.key === 'Escape') {
								event.preventDefault();
								event.stopPropagation();
								cancelPathInput();
							}
						}}
						on:blur={submitCreate}
					/>
				</div>
			{/if}

			<ul>
				{#each rows as row (row.path)}
					<li class="group">
						{#if renaming === row.path}
							<div
								class="flex items-center gap-2 py-1 pr-3"
								style="padding-left: {12 + row.depth * 14}px"
							>
								<input
									bind:this={pathInputElement}
									bind:value={pathInput}
									class="min-w-0 flex-1 text-xs font-mono bg-gray-50 dark:bg-gray-800/50 border border-gray-200 dark:border-gray-700 outline-hidden rounded-md px-1.5 py-0.5 focus:border-blue-400 dark:focus:border-blue-500"
									aria-label={$i18n.t('Rename or move')}
									on:keydown={(event) => {
										if (event.key === 'Enter') {
											event.preventDefault();
											submitRename();
										} else if (event.key === 'Escape') {
											event.preventDefault();
											event.stopPropagation();
											cancelPathInput();
										}
									}}
									on:blur={submitRename}
								/>
							</div>
						{:else}
							<div
								class="w-full flex items-center transition {row.type === 'file' &&
								row.path === selected
									? 'bg-gray-100 dark:bg-gray-800'
									: 'hover:bg-gray-50 dark:hover:bg-gray-850/60'}"
							>
								<button
									type="button"
									class="flex-1 flex items-center gap-1.5 py-1.5 pr-1 text-left min-w-0"
									style="padding-left: {12 + row.depth * 14}px"
									aria-expanded={row.type === 'directory' ? expanded.has(row.path) : undefined}
									on:click={() =>
										row.type === 'directory' ? toggleFolder(row.path) : open(row.path)}
								>
									{#if row.type === 'directory'}
										<ChevronRight
											className="size-3 shrink-0 text-gray-400 transition-transform {expanded.has(
												row.path
											)
												? 'rotate-90'
												: ''}"
											strokeWidth="2.5"
										/>
										<Folder className="size-4 shrink-0 text-blue-400 dark:text-blue-300" />
									{:else}
										<span class="size-3 shrink-0"></span>
										<Document
											className="size-4 shrink-0 {row.path === ROOT_FILE
												? 'text-amber-500 dark:text-amber-400'
												: 'text-gray-400'}"
										/>
									{/if}
									<span
										class="flex-1 text-xs truncate {row.path === ROOT_FILE
											? 'font-medium text-gray-900 dark:text-gray-100'
											: 'text-gray-800 dark:text-gray-200'}"
										title={row.path}
									>
										{row.name}
									</span>
									{#if row.type === 'file'}
										<span class="text-[10px] text-gray-400 shrink-0 tabular-nums group-hover:hidden">
											{formatFileSize(row.size)}
										</span>
									{/if}
								</button>

								<DropdownMenu.Root>
									<DropdownMenu.Trigger
										class="shrink-0 p-0.5 mr-1.5 rounded-lg transition md:opacity-0 md:group-hover:opacity-100 md:focus:opacity-100 text-gray-400 hover:text-gray-600 dark:text-gray-500 dark:hover:text-gray-300 hover:bg-gray-100 dark:hover:bg-gray-800"
										aria-label={$i18n.t('More')}
									>
										<EllipsisHorizontal className="size-3.5" />
									</DropdownMenu.Trigger>

									<DropdownMenu.Content
										strategy="fixed"
										class="w-full max-w-[170px] rounded-2xl p-1 z-[9999] bg-white dark:bg-gray-850 dark:text-white shadow-lg border border-gray-100 dark:border-gray-800"
										sideOffset={4}
										side="bottom"
										align="end"
										transition={flyAndScale}
									>
										{#if row.type === 'file'}
											<DropdownMenu.Item
												class="select-none flex rounded-xl py-1.5 px-3 w-full hover:bg-gray-50 dark:hover:bg-gray-800 transition items-center gap-2 text-sm cursor-pointer"
												on:click={() => download(row.path)}
											>
												<Download className="size-4" />
												<div class="flex items-center">{$i18n.t('Download')}</div>
											</DropdownMenu.Item>
										{/if}

										{#if !readOnly && row.path !== ROOT_FILE}
											<DropdownMenu.Item
												class="select-none flex rounded-xl py-1.5 px-3 w-full hover:bg-gray-50 dark:hover:bg-gray-800 transition items-center gap-2 text-sm cursor-pointer"
												on:click={() => startRename(row.path)}
											>
												<Pencil className="size-4" />
												<div class="flex items-center">{$i18n.t('Rename or move')}</div>
											</DropdownMenu.Item>
											<DropdownMenu.Item
												class="select-none flex rounded-xl py-1.5 px-3 w-full hover:bg-gray-50 dark:hover:bg-gray-800 transition items-center gap-2 text-sm cursor-pointer"
												on:click={() => {
													deletePath = row.path;
													showDeleteConfirm = true;
												}}
											>
												<GarbageBin className="size-4" />
												<div class="flex items-center">{$i18n.t('Delete')}</div>
											</DropdownMenu.Item>
										{/if}

										{#if row.type === 'directory' && readOnly}
											<div class="px-3 py-1.5 text-xs text-gray-400">{$i18n.t('Read Only')}</div>
										{/if}
									</DropdownMenu.Content>
								</DropdownMenu.Root>
							</div>
						{/if}
					</li>
				{/each}
			</ul>
		</div>

		{#if !readOnly}
			<div
				class="shrink-0 px-3 py-1.5 border-t border-gray-100 dark:border-gray-800 text-[10px] text-gray-400 dark:text-gray-500 truncate"
				title={'/' + currentDir}
			>
				{#if emptyFolders.length}
					{$i18n.t('Empty folders are not saved.')}
				{:else}
					{$i18n.t('New files go to')} <span class="font-mono">/{currentDir}</span>
				{/if}
			</div>
		{/if}
	</div>

	<!-- Selected file -->
	<div class="flex flex-col flex-1 min-w-0 min-h-0">
		<div
			class="flex items-center justify-between gap-3 px-4 py-2 border-b border-gray-100 dark:border-gray-800 bg-gray-50/50 dark:bg-gray-850/50"
		>
			<div class="flex items-center gap-2 min-w-0">
				<Document className="size-4 shrink-0 text-gray-400 dark:text-gray-500" />
				<span
					class="text-xs font-medium font-mono text-gray-500 dark:text-gray-400 truncate"
					title={selected}
				>
					{selected}
				</span>
				<span class="shrink-0 text-[10px] text-gray-400 dark:text-gray-500 font-mono">
					{#if selectedFile?.encoding === 'base64'}
						{$i18n.t('Binary')}
					{:else if selected === ROOT_FILE}
						{$i18n.t('Skill Instructions')}
					{:else}
						{language?.name ?? 'Text'}
					{/if}
				</span>
			</div>

			<div class="flex items-center gap-3 shrink-0 text-[10px] text-gray-400 dark:text-gray-500">
				{#if loadedPath && !loading}
					<span class="font-mono tabular-nums hidden sm:inline">
						{lineCount}
						{$i18n.t('lines')}
					</span>
				{/if}
				{#if loadedPath && !loading && /\.(md|markdown)$/i.test(selected)}
					<button
						type="button"
						class="text-xs font-medium text-gray-500 dark:text-gray-400 hover:text-gray-900 dark:hover:text-white transition"
						on:click={async () => {
							preview = !preview;
							if (preview) await renderPreview();
						}}
					>
						{preview ? (readOnly ? $i18n.t('View source') : $i18n.t('Edit')) : $i18n.t('Preview')}
					</button>
				{/if}
				{#if selectedFile}
					<Tooltip content={$i18n.t('Download')}>
						<button
							type="button"
							class="p-1 -m-1 rounded-lg text-gray-500 dark:text-gray-400 hover:text-gray-900 dark:hover:text-white transition"
							aria-label={$i18n.t('Download')}
							on:click={() => download(selected)}
						>
							<Download className="size-3.5" />
						</button>
					</Tooltip>
				{/if}
			</div>
		</div>

		{#if loadError}
			<div class="px-5 py-4 text-sm text-red-500" role="alert">{loadError}</div>
		{:else if loading}
			<div class="flex-1 flex justify-center items-center py-10">
				<Spinner className="size-5" />
			</div>
		{:else if objectUrl}
			{#if IMAGE_FILE.test(selected)}
				<div class="flex-1 min-h-0 overflow-auto p-4">
					<img src={objectUrl} alt={selected} class="max-w-full object-contain" />
				</div>
			{:else}
				<div class="px-5 py-4 text-sm text-gray-500 dark:text-gray-400">
					{$i18n.t('Binary file. Download it to open.')}
					{#if selectedFile}
						<span class="text-xs text-gray-400">({formatFileSize(selectedFile.size)})</span>
					{/if}
				</div>
			{/if}
		{:else if preview}
			<!-- svelte-ignore a11y-click-events-have-key-events a11y-no-static-element-interactions -->
			<div
				class="prose prose-sm dark:prose-invert max-w-none flex-1 min-h-0 overflow-y-auto px-5 py-4"
				on:click={onPreviewClick}
			>
				{@html previewHtml}
			</div>
		{:else if !loadedPath}
			<div class="px-5 py-4 text-sm text-gray-400">{$i18n.t('Select a file to view it.')}</div>
		{:else if readOnly}
			<div class="px-5 py-4 overflow-y-auto flex-1 min-h-0">
				<pre
					class="text-sm whitespace-pre-wrap font-mono leading-relaxed text-gray-700 dark:text-gray-300">{value}</pre>
			</div>
		{:else if plainText}
			<textarea
				class="w-full flex-1 min-h-0 text-sm bg-transparent outline-hidden resize-none font-mono px-5 py-4 leading-relaxed placeholder:text-gray-300 dark:placeholder:text-gray-600"
				bind:value
				placeholder={selected === ROOT_FILE
					? $i18n.t('Enter skill instructions in markdown...')
					: ''}
				aria-label={selected === ROOT_FILE ? $i18n.t('Skill Instructions') : selected}
			></textarea>
		{:else}
			<div class="flex-1 min-h-0 overflow-auto">
				{#key editorKey}
					<CodeEditor
						id={`skill-file-${editorKey}`}
						{value}
						lang={language?.name.toLowerCase() ?? ''}
						onChange={(text) => {
							value = text;
						}}
					/>
				{/key}
			</div>
		{/if}
	</div>
</div>
