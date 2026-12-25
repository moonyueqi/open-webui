<script lang="ts">
	import Fuse from 'fuse.js';
	import { toast } from 'svelte-sonner';
	import { v4 as uuidv4 } from 'uuid';
	import { PaneGroup, Pane, PaneResizer } from 'paneforge';

	import { onMount, getContext, onDestroy, tick } from 'svelte';
	const i18n = getContext('i18n');

	import { goto } from '$app/navigation';
	import { page } from '$app/stores';
	import {
		mobile,
		showSidebar,
		knowledge as _knowledge,
		config,
		user,
		settings
	} from '$lib/stores';

	import {
		updateFileDataContentById,
		uploadFile,
		deleteFileById,
		getFileById
	} from '$lib/apis/files';
	import {
		addFileToKnowledgeById,
		getKnowledgeById,
		removeFileFromKnowledgeById,
		resetKnowledgeById,
		updateFileFromKnowledgeById,
		updateKnowledgeById,
		updateKnowledgeAccessGrants,
		searchKnowledgeFilesById,
		createKnowledgeDirectory,
		updateKnowledgeDirectory,
		deleteKnowledgeDirectory,
		moveFileInKnowledge
	} from '$lib/apis/knowledge';
	import { processWeb, processYoutubeVideo } from '$lib/apis/retrieval';

	import { blobToFile, isYoutubeUrl } from '$lib/utils';

	import Spinner from '$lib/components/common/Spinner.svelte';
	import Files from './KnowledgeBase/Files.svelte';
	import AddFilesPlaceholder from '$lib/components/AddFilesPlaceholder.svelte';

	import AddContentMenu from './KnowledgeBase/AddContentMenu.svelte';
	import AddTextContentModal from './KnowledgeBase/AddTextContentModal.svelte';
	import NewDirectoryModal from './KnowledgeBase/NewDirectoryModal.svelte';
	import KnowledgeBreadcrumbs from './KnowledgeBase/KnowledgeBreadcrumbs.svelte';

	import SyncConfirmDialog from '../../common/ConfirmDialog.svelte';
	import ConfirmDialog from '../../common/ConfirmDialog.svelte';
	import Drawer from '$lib/components/common/Drawer.svelte';
	import FileItemModal from '$lib/components/common/FileItemModal.svelte';
	import ChevronLeft from '$lib/components/icons/ChevronLeft.svelte';
	import ArrowLeft from '$lib/components/icons/ArrowLeft.svelte';
	import LockClosed from '$lib/components/icons/LockClosed.svelte';
	import AccessControlModal from '../common/AccessControlModal.svelte';
	import Search from '$lib/components/icons/Search.svelte';
	import XMark from '$lib/components/icons/XMark.svelte';
	import FilesOverlay from '$lib/components/chat/MessageInput/FilesOverlay.svelte';
	import DropdownOptions from '$lib/components/common/DropdownOptions.svelte';
	import Pagination from '$lib/components/common/Pagination.svelte';
	import AttachWebpageModal from '$lib/components/chat/MessageInput/AttachWebpageModal.svelte';

	const ALLOWED_FILE_ACCEPT = '.pdf,.doc,.docx,.xls,.xlsx,.ppt,.pptx,.txt,.md,.csv,.epub,.mobi,.rtf,.json,.xml,.yaml,.yml,.html,.htm,.odt,.msg,.rst,.go,.py,.java,.sh,.bat,.ps1,.js,.ts,.css,.cpp,.hpp,.h,.c,.cs,.sql,.log,.ini,.pl,.pm,.r,.dart,.php,.lua,.conf,.rb,.rs,.scala,.swift,.vue,.svelte,.ex,.exs,.erl,.tsx,.jsx';
	const ALLOWED_EXTENSIONS = new Set(ALLOWED_FILE_ACCEPT.split(',').map(ext => ext.replace('.', '').toLowerCase()));

	const isAllowedFile = (filename: string) => {
		const ext = filename.split('.').pop()?.toLowerCase() ?? '';
		return ALLOWED_EXTENSIONS.has(ext);
	};

	let largeScreen = true;

	let pane;
	let showSidepanel = true;

	let showAddWebpageModal = false;
	let showAddTextContentModal = false;
	let showNewDirectoryModal = false;

	let showSyncConfirmModal = false;
	let showAccessControlModal = false;

	let minSize = 0;
	type Knowledge = {
		id: string;
		name: string;
		description: string;
		data: {
			file_ids: string[];
		};
		files: any[];
		access_grants?: any[];
		write_access?: boolean;
	};

	let id = null;
	let knowledge: Knowledge | null = null;
	let knowledgeId = null;

	let selectedFileId = null;
	let selectedFile = null;
	let selectedFileContent = '';
	let loadingFileContent = false;
	let showFilePreviewModal = false;

	let inputFiles = null;

	let query = '';
	let searchDebounceTimer: ReturnType<typeof setTimeout>;

	let viewOption = null;
	let sortKey = null;
	let direction = null;

	let currentPage = 1;
	let fileItems = null;
	let fileItemsTotal = null;

	// Directory state (null = root level)
	let currentDirectoryId: string | null = null;
	let directoryItems = [];
	let breadcrumbs = [];

	let showDeleteDirectoryConfirm = false;
	let pendingDeleteDirectory: { id: string; name: string } | null = null;
	let deleteDirectoryContents = true;

	// Only the latest listing request may update the view
	let itemsRequestId = 0;

	const reset = () => {
		currentPage = 1;
	};

	const init = async () => {
		reset();
		await getItemsPage();
	};

	// Debounce only query changes
	$: if (query !== undefined) {
		clearTimeout(searchDebounceTimer);

		searchDebounceTimer = setTimeout(() => {
			getItemsPage();
		}, 300);
	}

	// Immediate response to filter/pagination changes
	$: if (
		knowledgeId !== null &&
		viewOption !== undefined &&
		sortKey !== undefined &&
		direction !== undefined &&
		currentPage !== undefined &&
		currentDirectoryId !== undefined
	) {
		getItemsPage();
	}

	$: if (
		query !== undefined &&
		viewOption !== undefined &&
		sortKey !== undefined &&
		direction !== undefined
	) {
		reset();
	}

	const getItemsPage = async () => {
		if (knowledgeId === null) return;

		const requestId = ++itemsRequestId;

		fileItems = null;
		fileItemsTotal = null;

		if (sortKey === null) {
			direction = null;
		}

		// A search covers the whole knowledge base, browsing only the current directory
		const searching = !!query;

		const res = await searchKnowledgeFilesById(
			localStorage.token,
			knowledge.id,
			query,
			viewOption,
			sortKey,
			direction,
			currentPage,
			searching ? undefined : currentDirectoryId
		).catch(() => {
			return null;
		});

		// A newer request was made meanwhile, e.g. another directory was opened
		if (requestId !== itemsRequestId) return res;

		if (res) {
			if (!searching && currentDirectoryId !== null && (res.breadcrumbs ?? []).length === 0) {
				// The directory is gone (deleted from another session): fall back to the root level
				currentDirectoryId = null;
				return res;
			}

			fileItems = res.items;
			fileItemsTotal = res.total;
			directoryItems = searching ? [] : (res.directories ?? []);
			if (!searching) {
				breadcrumbs = res.breadcrumbs ?? [];
			}
		}
		return res;
	};

	const fileSelectHandler = async (file) => {
		selectedFile = file;
		selectedFileContent = '';
		loadingFileContent = true;

		// The file list carries no extracted text, so it is fetched per file.
		const res = await getFileById(localStorage.token, file.id).catch(() => null);

		// Another file was opened, or the drawer closed, while this one loaded
		if (selectedFile?.id !== file.id) return;

		if (res) {
			selectedFileContent = res?.data?.content || '';
			loadingFileContent = false;
		} else {
			// Leaving the editor open with an empty box would let Save wipe the content
			toast.error($i18n.t('Failed to load file content.'));
			selectedFileId = null;
			selectedFile = null;
			loadingFileContent = false;
		}
	};

	const PREVIEWABLE_EXTENSIONS = new Set([
		'pdf', 'docx', 'pptx', 'xls', 'xlsx', 'csv', 'md',
		'png', 'jpg', 'jpeg', 'gif', 'webp', 'svg', 'bmp',
		'mp3', 'wav', 'ogg', 'm4a'
	]);

	// Whether the original file can be shown as more than its extracted text
	const hasOriginalPreview = (file) => {
		const name = file?.meta?.name ?? file?.filename ?? '';
		return PREVIEWABLE_EXTENSIONS.has(name.split('.').pop()?.toLowerCase() ?? '');
	};

	// The file open in the drawer, in the shape FileItemModal expects
	let previewItem = null;
	$: if (selectedFile?.id !== previewItem?.id) {
		showFilePreviewModal = false;
		previewItem = selectedFile
			? {
					type: 'file',
					id: selectedFile.id,
					name: selectedFile?.meta?.name ?? selectedFile?.filename ?? '',
					meta: selectedFile?.meta,
					size: selectedFile?.meta?.size
				}
			: null;
	}

	const createFileFromText = (name, content) => {
		const blob = new Blob([content], { type: 'text/plain' });
		const file = blobToFile(blob, `${name}.txt`);

		console.log(file);
		return file;
	};

	const uploadWeb = async (urls) => {
		if (!Array.isArray(urls)) {
			urls = [urls];
		}

		// Captured up front so the pages land where they were added from,
		// even if another directory is opened while they are processed
		const directoryId = currentDirectoryId;

		const newFileItems = urls.map((url) => ({
			type: 'file',
			file: '',
			id: null,
			url: url,
			name: url,
			size: null,
			status: 'uploading',
			error: '',
			itemId: uuidv4()
		}));

		// Display all items at once
		fileItems = [...newFileItems, ...(fileItems ?? [])];

		for (const fileItem of newFileItems) {
			try {
				console.log(fileItem);
				const res = await processWeb(localStorage.token, '', fileItem.url, false).catch((e) => {
					console.error('Error processing web URL:', e);
					return null;
				});

				if (res) {
					console.log(res);
					const file = createFileFromText(
						// Use URL as filename, sanitized
						fileItem.url
							.replace(/[^a-z0-9]/gi, '_')
							.toLowerCase()
							.slice(0, 50),
						res.content
					);

					const uploadedFile = await uploadFile(localStorage.token, file).catch((e) => {
						toast.error(`${e}`);
						return null;
					});

					if (uploadedFile) {
						console.log(uploadedFile);
						// fileItems is null while the listing reloads, e.g. after opening another directory
						fileItems = (fileItems ?? []).map((item) => {
							if (item.itemId === fileItem.itemId) {
								item.id = uploadedFile.id;
							}
							return item;
						});

						if (uploadedFile.error) {
							console.warn('File upload warning:', uploadedFile.error);
							toast.warning(uploadedFile.error);
							fileItems = fileItems.filter((file) => file.id !== uploadedFile.id);
						} else {
							await addFileHandler(uploadedFile.id, directoryId);
						}
					} else {
						toast.error($i18n.t('Failed to upload file.'));
					}
				} else {
					// remove the item from fileItems
					fileItems = (fileItems ?? []).filter((item) => item.itemId !== fileItem.itemId);
					toast.error($i18n.t('Failed to process URL: {{url}}', { url: fileItem.url }));
				}
			} catch (e) {
				// remove the item from fileItems
				fileItems = (fileItems ?? []).filter((item) => item.itemId !== fileItem.itemId);
				toast.error(`${e}`);
			}
		}
	};

	// directoryId defaults to the directory open when the upload starts; batch
	// callers pass it explicitly so every file of the batch lands in the same place
	const uploadFileHandler = async (file, directoryId: string | null = currentDirectoryId) => {
		console.log(file);

		const fileItem = {
			type: 'file',
			file: '',
			id: null,
			url: '',
			name: file.name,
			size: file.size,
			status: 'uploading',
			error: '',
			itemId: uuidv4()
		};

		if (fileItem.size == 0) {
			toast.error($i18n.t('You cannot upload an empty file.'));
			return null;
		}

		if (
			($config?.file?.max_size ?? null) !== null &&
			file.size > ($config?.file?.max_size ?? 0) * 1024 * 1024
		) {
			console.log('File exceeds max size limit:', {
				fileSize: file.size,
				maxSize: ($config?.file?.max_size ?? 0) * 1024 * 1024
			});
			toast.error(
				$i18n.t(`File size should not exceed {{maxSize}} MB.`, {
					maxSize: $config?.file?.max_size
				})
			);
			return;
		}

		fileItems = [fileItem, ...(fileItems ?? [])];
		try {
			let metadata = {
				knowledge_id: knowledge.id,
				// If the file is an audio file, provide the language for STT.
				...((file.type.startsWith('audio/') || file.type.startsWith('video/')) &&
				$settings?.audio?.stt?.language
					? {
							language: $settings?.audio?.stt?.language
						}
					: {})
			};

			const uploadedFile = await uploadFile(localStorage.token, file, metadata).catch((e) => {
				toast.error(`${e}`);
				return null;
			});

			if (uploadedFile) {
				console.log(uploadedFile);
				// fileItems is null while the listing reloads, e.g. after opening another directory
				fileItems = (fileItems ?? []).map((item) => {
					if (item.itemId === fileItem.itemId) {
						item.id = uploadedFile.id;
					}
					return item;
				});

				if (uploadedFile.error) {
					console.warn('File upload warning:', uploadedFile.error);
					toast.warning(uploadedFile.error);
					fileItems = fileItems.filter((file) => file.id !== uploadedFile.id);
				} else {
					await addFileHandler(uploadedFile.id, directoryId);
				}
			} else {
				toast.error($i18n.t('Failed to upload file.'));
			}
		} catch (e) {
			toast.error(`${e}`);
		}
	};

	const uploadDirectoryHandler = async (directoryId: string | null = currentDirectoryId) => {
		// Check if File System Access API is supported
		const isFileSystemAccessSupported = 'showDirectoryPicker' in window;

		try {
			if (isFileSystemAccessSupported) {
				// Modern browsers (Chrome, Edge) implementation
				await handleModernBrowserUpload(directoryId);
			} else {
				// Firefox fallback
				await handleFirefoxUpload(directoryId);
			}
		} catch (error) {
			handleUploadError(error);
		}
	};

	// Helper function to check if a path contains hidden folders
	const hasHiddenFolder = (path) => {
		return path.split('/').some((part) => part.startsWith('.'));
	};

	// Modern browsers implementation using File System Access API
	const handleModernBrowserUpload = async (directoryId: string | null = currentDirectoryId) => {
		const dirHandle = await window.showDirectoryPicker();
		let totalFiles = 0;
		let uploadedFiles = 0;
		let skippedFiles = 0;

		const updateProgress = () => {
			const percentage = (uploadedFiles / totalFiles) * 100;
			toast.info(
				$i18n.t('Upload Progress: {{uploadedFiles}}/{{totalFiles}} ({{percentage}}%)', {
					uploadedFiles: uploadedFiles,
					totalFiles: totalFiles,
					percentage: percentage.toFixed(2)
				})
			);
		};

		async function countFiles(dirHandle) {
			for await (const entry of dirHandle.values()) {
				if (entry.name.startsWith('.')) continue;

				if (entry.kind === 'file') {
					if (isAllowedFile(entry.name)) {
						totalFiles++;
					} else {
						skippedFiles++;
					}
				} else if (entry.kind === 'directory') {
					if (!entry.name.startsWith('.')) {
						await countFiles(entry);
					}
				}
			}
		}

		async function processDirectory(dirHandle, path = '') {
			for await (const entry of dirHandle.values()) {
				if (entry.name.startsWith('.')) continue;

				const entryPath = path ? `${path}/${entry.name}` : entry.name;

				if (hasHiddenFolder(entryPath)) continue;

				if (entry.kind === 'file') {
					if (!isAllowedFile(entry.name)) continue;

					const file = await entry.getFile();
					const fileWithPath = new File([file], entryPath, { type: file.type });

					await uploadFileHandler(fileWithPath, directoryId);
					uploadedFiles++;
					updateProgress();
				} else if (entry.kind === 'directory') {
					if (!entry.name.startsWith('.')) {
						await processDirectory(entry, entryPath);
					}
				}
			}
		}

		await countFiles(dirHandle);
		if (skippedFiles > 0) {
			toast.warning(
				$i18n.t('{{count}} file(s) skipped due to unsupported file type.', { count: skippedFiles })
			);
		}
		updateProgress();

		if (totalFiles > 0) {
			await processDirectory(dirHandle);
		} else {
			console.log('No files to upload.');
		}
	};

	// Firefox fallback implementation using traditional file input
	const handleFirefoxUpload = async (directoryId: string | null = currentDirectoryId) => {
		return new Promise((resolve, reject) => {
			const input = document.createElement('input');
			input.type = 'file';
			input.webkitdirectory = true;
			input.directory = true;
			input.multiple = true;
			input.style.display = 'none';

			document.body.appendChild(input);

			input.onchange = async () => {
				try {
					const allFiles = Array.from(input.files)
						.filter((file) => !hasHiddenFolder(file.webkitRelativePath));

					const files = allFiles.filter((file) => isAllowedFile(file.name));
					const skipped = allFiles.length - files.length;

					if (skipped > 0) {
						toast.warning(
							$i18n.t('{{count}} file(s) skipped due to unsupported file type.', { count: skipped })
						);
					}

					let totalFiles = files.length;
					let uploadedFiles = 0;

					const updateProgress = () => {
						const percentage = (uploadedFiles / totalFiles) * 100;
						toast.info(
							$i18n.t('Upload Progress: {{uploadedFiles}}/{{totalFiles}} ({{percentage}}%)', {
								uploadedFiles: uploadedFiles,
								totalFiles: totalFiles,
								percentage: percentage.toFixed(2)
							})
						);
					};

					updateProgress();

					for (const file of files) {
						if (!file.name.startsWith('.')) {
							const relativePath = file.webkitRelativePath || file.name;
							const fileWithPath = new File([file], relativePath, { type: file.type });

							await uploadFileHandler(fileWithPath, directoryId);
							uploadedFiles++;
							updateProgress();
						}
					}

					document.body.removeChild(input);
					resolve();
				} catch (error) {
					reject(error);
				}
			};

			input.onerror = (error) => {
				document.body.removeChild(input);
				reject(error);
			};

			input.click();
		});
	};

	// Error handler
	const handleUploadError = (error) => {
		if (error.name === 'AbortError') {
			toast.info($i18n.t('Directory selection was cancelled'));
		} else {
			toast.error($i18n.t('Error accessing directory'));
			console.error('Directory access error:', error);
		}
	};

	// Helper function to maintain file paths within zip
	const syncDirectoryHandler = async () => {
		// Content inside directories counts too, not only the files listed at this level
		if (
			(fileItems?.length ?? 0) > 0 ||
			directoryItems.length > 0 ||
			currentDirectoryId !== null
		) {
			const res = await resetKnowledgeById(localStorage.token, id).catch((e) => {
				toast.error(`${e}`);
			});

			if (res) {
				// The reset removed every directory, so the sync starts over from the root
				fileItems = [];
				directoryItems = [];
				breadcrumbs = [];
				currentDirectoryId = null;
				toast.success($i18n.t('Knowledge reset successfully.'));

				// Upload directory
				uploadDirectoryHandler(null);
			}
		} else {
			uploadDirectoryHandler(null);
		}
	};

	const addFileHandler = async (fileId, directoryId: string | null = currentDirectoryId) => {
		const res = await addFileToKnowledgeById(localStorage.token, id, fileId, directoryId).catch(
			(e) => {
				toast.error(`${e}`);
				return null;
			}
		);

		if (res) {
			toast.success($i18n.t('File added successfully.'));
			init();
		} else {
			toast.error($i18n.t('Failed to add file.'));
			fileItems = (fileItems ?? []).filter((file) => file.id !== fileId);
		}
	};

	// Directory handlers
	const navigateToDirectory = (directoryId: string | null) => {
		if (directoryId === currentDirectoryId) return;

		selectedFileId = null;
		selectedFile = null;
		currentPage = 1;
		// The listing reloads through the reactive block watching currentDirectoryId
		currentDirectoryId = directoryId;
	};

	const createDirectoryHandler = async (name: string) => {
		const res = await createKnowledgeDirectory(
			localStorage.token,
			knowledge.id,
			name,
			currentDirectoryId
		).catch((e) => {
			toast.error(`${e}`);
			return null;
		});

		if (res) {
			toast.success($i18n.t('Directory created.'));
			getItemsPage();
		}
	};

	const renameDirectoryHandler = async (dirId: string, name: string) => {
		const res = await updateKnowledgeDirectory(localStorage.token, knowledge.id, dirId, {
			name
		}).catch((e) => {
			toast.error(`${e}`);
			return null;
		});

		if (res) {
			toast.success($i18n.t('Directory renamed.'));
			getItemsPage();
		}
	};

	const confirmDeleteDirectory = (dirId: string) => {
		const directory = directoryItems.find((dir) => dir.id === dirId);
		if (!directory) return;

		pendingDeleteDirectory = { id: directory.id, name: directory.name };
		deleteDirectoryContents = true;
		showDeleteDirectoryConfirm = true;
	};

	const deleteDirectoryHandler = async (moveFiles: boolean) => {
		if (!pendingDeleteDirectory) return;

		const res = await deleteKnowledgeDirectory(
			localStorage.token,
			knowledge.id,
			pendingDeleteDirectory.id,
			moveFiles
		).catch((e) => {
			toast.error(`${e}`);
			return null;
		});

		if (res) {
			toast.success($i18n.t('Directory deleted.'));
			getItemsPage();
		}
		pendingDeleteDirectory = null;
	};

	const moveFileToDirectoryHandler = async (fileId: string, directoryId: string | null) => {
		// Dropped back where it already is, e.g. on the breadcrumb of the open directory
		const file = (fileItems ?? []).find((item) => item.id === fileId);
		if (file && (file.directory_id ?? null) === directoryId) return;

		const res = await moveFileInKnowledge(
			localStorage.token,
			knowledge.id,
			fileId,
			directoryId
		).catch((e) => {
			toast.error(`${e}`);
			return null;
		});

		if (res) {
			toast.success($i18n.t('File moved.'));
			if (selectedFileId === fileId) {
				selectedFileId = null;
				selectedFile = null;
			}
			getItemsPage();
		}
	};

	const moveDirectoryHandler = async (dirId: string, targetParentId: string | null) => {
		if (dirId === targetParentId) return;

		const directory = directoryItems.find((dir) => dir.id === dirId);
		if (directory && (directory.parent_id ?? null) === targetParentId) return;

		const res = await updateKnowledgeDirectory(localStorage.token, knowledge.id, dirId, {
			parent_id: targetParentId
		}).catch((e) => {
			toast.error(`${e}`);
			return null;
		});

		if (res) {
			toast.success($i18n.t('Directory moved.'));
			getItemsPage();
		}
	};

	const deleteFileHandler = async (fileId) => {
		try {
			console.log('Starting file deletion process for:', fileId);

			// Remove from knowledge base only
			const res = await removeFileFromKnowledgeById(localStorage.token, id, fileId);
			console.log('Knowledge base updated:', res);

			if (res) {
				toast.success($i18n.t('File removed successfully.'));
				await init();
			}
		} catch (e) {
			console.error('Error in deleteFileHandler:', e);
			toast.error(`${e}`);
		}
	};

	let debounceTimeout = null;
	let mediaQuery;

	let dragged = false;
	let isSaving = false;

	const updateFileContentHandler = async () => {
		if (isSaving) {
			console.log('Save operation already in progress, skipping...');
			return;
		}

		// The editor is still empty until the content arrives
		if (loadingFileContent) {
			return;
		}

		isSaving = true;

		try {
			const res = await updateFileDataContentById(
				localStorage.token,
				selectedFile.id,
				selectedFileContent
			).catch((e) => {
				toast.error(`${e}`);
				return null;
			});

			if (res) {
				toast.success($i18n.t('File content updated successfully.'));

				selectedFileId = null;
				selectedFile = null;
				selectedFileContent = '';

				await init();
			}
		} finally {
			isSaving = false;
		}
	};

	const changeDebounceHandler = () => {
		console.log('debounce');
		if (debounceTimeout) {
			clearTimeout(debounceTimeout);
		}

		debounceTimeout = setTimeout(async () => {
			if (knowledge.name.trim() === '') {
				toast.error($i18n.t('Please enter a knowledge base name.'));
				return;
			}

			const res = await updateKnowledgeById(localStorage.token, id, {
				...knowledge,
				name: knowledge.name,
				description: knowledge.description,
				access_grants: knowledge.access_grants ?? []
			}).catch((e) => {
				toast.error(`${e}`);
			});

			if (res) {
				toast.success($i18n.t('Knowledge updated successfully'));
			}
		}, 1000);
	};

	const handleMediaQuery = async (e) => {
		if (e.matches) {
			largeScreen = true;
		} else {
			largeScreen = false;
		}
	};

	const onDragOver = (e) => {
		e.preventDefault();

		// Check if a file is being draggedOver.
		if (e.dataTransfer?.types?.includes('Files')) {
			dragged = true;
		} else {
			dragged = false;
		}
	};

	const onDragLeave = () => {
		dragged = false;
	};

	const onDrop = async (e) => {
		e.preventDefault();
		dragged = false;

		if (!knowledge?.write_access) {
			toast.error($i18n.t('You do not have permission to upload files to this knowledge base.'));
			return;
		}

		// Everything dropped goes to the directory that was open at the time of the drop
		const directoryId = currentDirectoryId;

		const handleUploadingFileFolder = (items) => {
			for (const item of items) {
				if (item.isFile) {
					item.file((file) => {
						if (isAllowedFile(file.name)) {
							uploadFileHandler(file, directoryId);
						} else {
							toast.warning($i18n.t('Skipped unsupported file: {{name}}', { name: file.name }));
						}
					});
					continue;
				}

				const wkentry = item.webkitGetAsEntry();
				const isDirectory = wkentry.isDirectory;
				if (isDirectory) {
					wkentry.createReader().readEntries(
						(entries) => {
							handleUploadingFileFolder(entries);
						},
						(error) => {
							console.error('Error reading directory entries:', error);
						}
					);
				} else {
					const file = item.getAsFile();
					if (file && isAllowedFile(file.name)) {
						uploadFileHandler(file, directoryId);
					} else if (file) {
						toast.warning($i18n.t('Skipped unsupported file: {{name}}', { name: file.name }));
					}
				}
			}
		};

		if (e.dataTransfer?.types?.includes('Files')) {
			if (e.dataTransfer?.files) {
				const inputItems = e.dataTransfer?.items;

				if (inputItems && inputItems.length > 0) {
					handleUploadingFileFolder(inputItems);
				} else {
					toast.error($i18n.t(`File not found.`));
				}
			}
		}
	};

	onMount(async () => {
		// listen to resize 1024px
		mediaQuery = window.matchMedia('(min-width: 1024px)');

		mediaQuery.addEventListener('change', handleMediaQuery);
		handleMediaQuery(mediaQuery);

		// Select the container element you want to observe
		const container = document.getElementById('collection-container');

		// initialize the minSize based on the container width
		minSize = !largeScreen ? 100 : Math.floor((300 / container.clientWidth) * 100);

		// Create a new ResizeObserver instance
		const resizeObserver = new ResizeObserver((entries) => {
			for (let entry of entries) {
				const width = entry.contentRect.width;
				// calculate the percentage of 300
				const percentage = (300 / width) * 100;
				// set the minSize to the percentage, must be an integer
				minSize = !largeScreen ? 100 : Math.floor(percentage);

				if (showSidepanel) {
					if (pane && pane.isExpanded() && pane.getSize() < minSize) {
						pane.resize(minSize);
					}
				}
			}
		});

		// Start observing the container's size changes
		resizeObserver.observe(container);

		if (pane) {
			pane.expand();
		}

		id = $page.params.id;
		const res = await getKnowledgeById(localStorage.token, id).catch((e) => {
			toast.error(`${e}`);
			return null;
		});

		if (res) {
			knowledge = res;
			if (!Array.isArray(knowledge?.access_grants)) {
				knowledge.access_grants = [];
			}
			knowledgeId = knowledge?.id;
		} else {
			goto('/workspace/knowledge');
		}

		const dropZone = document.querySelector('body');
		dropZone?.addEventListener('dragover', onDragOver);
		dropZone?.addEventListener('drop', onDrop);
		dropZone?.addEventListener('dragleave', onDragLeave);
	});

	onDestroy(() => {
		clearTimeout(searchDebounceTimer);
		mediaQuery?.removeEventListener('change', handleMediaQuery);
		const dropZone = document.querySelector('body');
		dropZone?.removeEventListener('dragover', onDragOver);
		dropZone?.removeEventListener('drop', onDrop);
		dropZone?.removeEventListener('dragleave', onDragLeave);
	});

	const decodeString = (str: string) => {
		try {
			return decodeURIComponent(str);
		} catch (e) {
			return str;
		}
	};
</script>

<FilesOverlay show={dragged} />
<SyncConfirmDialog
	bind:show={showSyncConfirmModal}
	message={$i18n.t(
		'This will reset the knowledge base and sync all files. Do you wish to continue?'
	)}
	on:confirm={() => {
		syncDirectoryHandler();
	}}
/>

<AttachWebpageModal
	bind:show={showAddWebpageModal}
	onSubmit={async (e) => {
		uploadWeb(e.data);
	}}
/>

<AddTextContentModal
	bind:show={showAddTextContentModal}
	on:submit={(e) => {
		const file = createFileFromText(e.detail.name, e.detail.content);
		uploadFileHandler(file);
	}}
/>

{#if previewItem}
	{#key previewItem.id}
		<FileItemModal bind:show={showFilePreviewModal} item={previewItem} initialTab="preview" />
	{/key}
{/if}

<NewDirectoryModal
	bind:show={showNewDirectoryModal}
	on:submit={(e) => {
		createDirectoryHandler(e.detail.name);
	}}
/>

<ConfirmDialog
	bind:show={showDeleteDirectoryConfirm}
	title={$i18n.t('Delete directory?')}
	on:confirm={() => {
		deleteDirectoryHandler(!deleteDirectoryContents);
	}}
	on:cancel={() => {
		pendingDeleteDirectory = null;
	}}
>
	<div class="text-sm text-gray-500 flex-1">
		{$i18n.t('Are you sure you want to delete the directory "{{name}}"?', {
			name: pendingDeleteDirectory?.name ?? ''
		})}
	</div>

	<label class="flex items-center gap-2 mt-3 text-sm text-gray-700 dark:text-gray-300 cursor-pointer">
		<input type="checkbox" bind:checked={deleteDirectoryContents} />
		<span>{$i18n.t('Delete all contents inside this directory')}</span>
	</label>
	<div class="mt-1 text-xs text-gray-500">
		{#if deleteDirectoryContents}
			{$i18n.t('The files and subdirectories inside it will be deleted as well.')}
		{:else}
			{$i18n.t(
				'Files inside it and its subdirectories will be moved to the parent directory.'
			)}
		{/if}
	</div>
</ConfirmDialog>

<input
	id="files-input"
	bind:files={inputFiles}
	type="file"
	multiple
	hidden
	accept={ALLOWED_FILE_ACCEPT}
	on:change={async () => {
		if (inputFiles && inputFiles.length > 0) {
			const directoryId = currentDirectoryId;
			for (const file of inputFiles) {
				await uploadFileHandler(file, directoryId);
			}

			inputFiles = null;
			const fileInputElement = document.getElementById('files-input');

			if (fileInputElement) {
				fileInputElement.value = '';
			}
		} else {
			toast.error($i18n.t(`File not found.`));
		}
	}}
/>

<div class="flex flex-col w-full flex-1 min-h-0" id="collection-container">
	{#if id && knowledge}
		<AccessControlModal
			bind:show={showAccessControlModal}
			bind:accessGrants={knowledge.access_grants}
			share={$user?.permissions?.sharing?.knowledge || $user?.role === 'admin'}
			sharePublic={$user?.permissions?.sharing?.public_knowledge || $user?.role === 'admin'}
			shareUsers={($user?.permissions?.access_grants?.allow_users ?? true) ||
				$user?.role === 'admin'}
			onChange={async () => {
				try {
					await updateKnowledgeAccessGrants(localStorage.token, id, knowledge.access_grants ?? []);
					toast.success($i18n.t('Saved'));
				} catch (error) {
					toast.error(`${error}`);
				}
			}}
			accessRoles={['read', 'write']}
		/>

		<div class="flex flex-col gap-2 px-1 mt-1.5 mb-4 shrink-0">
			<div class="flex justify-between items-center">
				<div class="flex items-center gap-3 min-w-0 flex-1">
					<button
						class="flex items-center justify-center w-9 h-9 rounded-xl bg-gray-100 hover:bg-gray-200 dark:bg-gray-800 dark:hover:bg-gray-700 transition-colors shrink-0"
						aria-label={$i18n.t('Back')}
						on:click={() => {
							goto('/workspace/knowledge');
						}}
					>
						<ArrowLeft className="size-4 text-gray-600 dark:text-gray-300" strokeWidth="2" />
					</button>

					<div class="flex items-center justify-center w-9 h-9 rounded-xl bg-emerald-500/10 dark:bg-emerald-500/15 shrink-0">
						<svg xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" stroke-width="1.5" stroke="currentColor" class="size-5 text-emerald-600 dark:text-emerald-400">
							<path stroke-linecap="round" stroke-linejoin="round" d="M2.25 12.75V12A2.25 2.25 0 0 1 4.5 9.75h15A2.25 2.25 0 0 1 21.75 12v.75m-8.69-6.44-2.12-2.12a1.5 1.5 0 0 0-1.061-.44H4.5A2.25 2.25 0 0 0 2.25 6v12a2.25 2.25 0 0 0 2.25 2.25h15A2.25 2.25 0 0 0 21.75 18V9a2.25 2.25 0 0 0-2.25-2.25h-5.379a1.5 1.5 0 0 1-1.06-.44Z" />
						</svg>
					</div>

					<div class="min-w-0 flex-1">
						<div class="flex items-center gap-2">
							<input
								type="text"
								class="text-xl font-semibold bg-transparent outline-hidden border-none p-0 focus:ring-0"
								bind:value={knowledge.name}
								aria-label={$i18n.t('Knowledge Name')}
								placeholder={$i18n.t('Knowledge Name')}
								disabled={!knowledge?.write_access}
								on:input={() => {
									changeDebounceHandler();
								}}
							/>
						</div>
						<div class="flex items-center gap-2">
							<input
								type="text"
								class="text-xs text-gray-500 dark:text-gray-400 bg-transparent outline-hidden border-none p-0 w-full focus:ring-0"
								bind:value={knowledge.description}
								aria-label={$i18n.t('Knowledge Description')}
								placeholder={$i18n.t('Knowledge Description')}
								disabled={!knowledge?.write_access}
								on:input={() => {
									changeDebounceHandler();
								}}
							/>
						</div>
					</div>
				</div>

				<div class="flex items-center gap-1.5">
					{#if knowledge?.user_id === $user?.id || $user?.role === 'admin'}
						<button
							class="px-3 py-2 rounded-xl bg-gray-100 hover:bg-gray-200 text-gray-700 dark:bg-gray-800 dark:hover:bg-gray-700 dark:text-gray-200 transition font-medium text-sm flex items-center gap-1.5 border border-gray-200/60 dark:border-gray-700/60"
							type="button"
							on:click={() => {
								showAccessControlModal = true;
							}}
						>
							<LockClosed strokeWidth="2.5" className="size-3.5" />
							<div class="hidden md:block text-xs">{$i18n.t('Access')}</div>
						</button>
					{:else if !knowledge?.write_access}
						<div class="px-3 py-2 rounded-xl bg-gray-50 dark:bg-gray-800 text-xs text-gray-500 dark:text-gray-400 border border-gray-200/60 dark:border-gray-700/60">
							{$i18n.t('Read Only')}
						</div>
					{/if}
				</div>
			</div>
		</div>

		<div
			class="pt-2.5 bg-white dark:bg-gray-900 rounded-2xl border border-gray-200/60 dark:border-gray-800/60 shadow-sm flex-1 min-h-0 flex flex-col overflow-hidden"
		>
			<div class="flex w-full space-x-2 py-0.5 px-4 pb-2.5 shrink-0">
				<div class="flex flex-1 items-center bg-gray-50 dark:bg-gray-850 rounded-xl px-3 py-1.5 transition focus-within:ring-2 focus-within:ring-gray-300/50 dark:focus-within:ring-gray-600/50 focus-within:bg-white dark:focus-within:bg-gray-900">
					<Search className="size-3.5 text-gray-400 shrink-0" />
					<input
						class="w-full text-sm py-0.5 pl-2 outline-hidden bg-transparent placeholder:text-gray-400"
						bind:value={query}
						aria-label={$i18n.t('Search Collection')}
						placeholder={$i18n.t('Search Collection')}
						on:focus={() => {
							selectedFileId = null;
						}}
					/>
					{#if query}
						<button
							class="p-0.5 rounded-full hover:bg-gray-200 dark:hover:bg-gray-700 transition ml-1"
							aria-label={$i18n.t('Clear search')}
							on:click={() => {
								query = '';
							}}
						>
							<XMark className="size-3" strokeWidth="2" />
						</button>
					{/if}
				</div>

				{#if knowledge?.write_access}
					<div class="shrink-0">
						<AddContentMenu
							onUpload={(data) => {
								if (data.type === 'directory') {
									uploadDirectoryHandler();
								} else if (data.type === 'new_directory') {
									showNewDirectoryModal = true;
								} else if (data.type === 'web') {
									showAddWebpageModal = true;
								} else if (data.type === 'text') {
									showAddTextContentModal = true;
								} else {
									document.getElementById('files-input').click();
								}
							}}
							onSync={() => {
								showSyncConfirmModal = true;
							}}
						/>
					</div>
				{/if}
			</div>

			<div class="px-3.5 flex justify-between shrink-0">
				<div
					class="flex w-full bg-transparent overflow-x-auto scrollbar-none"
					on:wheel={(e) => {
						if (e.deltaY !== 0) {
							e.preventDefault();
							e.currentTarget.scrollLeft += e.deltaY;
						}
					}}
				>
					<div
						class="flex gap-2 w-fit text-center text-sm rounded-full bg-transparent px-0.5 whitespace-nowrap"
					>
						<DropdownOptions
							align="start"
							className="flex w-full items-center gap-2 truncate px-3 py-1.5 text-sm bg-gray-50 dark:bg-gray-850 rounded-xl placeholder-gray-400 outline-hidden focus:outline-hidden"
							bind:value={viewOption}
							items={[
								{ value: null, label: $i18n.t('All') },
								{ value: 'created', label: $i18n.t('Created by you') },
								{ value: 'shared', label: $i18n.t('Shared with you') }
							]}
							onChange={(value) => {
								if (value) {
									localStorage.workspaceViewOption = value;
								} else {
									delete localStorage.workspaceViewOption;
								}
							}}
						/>

						<DropdownOptions
							align="start"
							bind:value={sortKey}
							placeholder={$i18n.t('Sort')}
							items={[
								{ value: 'name', label: $i18n.t('Name') },
								{ value: 'created_at', label: $i18n.t('Created At') },
								{ value: 'updated_at', label: $i18n.t('Updated At') }
							]}
						/>

						{#if sortKey}
							<DropdownOptions
								align="start"
								bind:value={direction}
								items={[
									{ value: 'asc', label: $i18n.t('Asc') },
									{ value: null, label: $i18n.t('Desc') }
								]}
							/>
						{/if}
					</div>
				</div>
			</div>

			{#if !query && currentDirectoryId !== null}
				<div class="px-4 pt-2 shrink-0">
					<KnowledgeBreadcrumbs
						rootLabel={knowledge.name}
						{breadcrumbs}
						onNavigate={(dirId) => navigateToDirectory(dirId)}
						onMoveFile={(fileId, dirId) => moveFileToDirectoryHandler(fileId, dirId)}
						onMoveDir={(dirId, targetId) => moveDirectoryHandler(dirId, targetId)}
					/>
				</div>
			{/if}

			{#if fileItems !== null && fileItemsTotal !== null}
				<div class="flex flex-row flex-1 min-h-0 gap-3 px-2.5 mt-2">
					<div class="flex-1 flex min-h-0">
						<div class="flex flex-col w-full rounded-lg min-h-0">
							<div class="w-full flex-1 flex flex-col min-h-0">
								{#if fileItems.length > 0 || directoryItems.length > 0}
									<div class="flex-1 min-h-0 overflow-y-auto w-full scrollbar-hidden">
										<Files
											files={fileItems}
											directories={directoryItems}
											showDirectoryPath={!!query}
											{knowledge}
											{selectedFileId}
											onClick={(fileId) => {
												selectedFileId = fileId;

												if (fileItems) {
													const file = fileItems.find((file) => file.id === selectedFileId);
													if (file) {
														fileSelectHandler(file);
													} else {
														selectedFile = null;
													}
												}
											}}
											onDelete={(fileId) => {
												selectedFileId = null;
												selectedFile = null;

												deleteFileHandler(fileId);
											}}
											onNavigateDirectory={(dirId) => navigateToDirectory(dirId)}
											onRenameDirectory={(dirId, name) => renameDirectoryHandler(dirId, name)}
											onDeleteDirectory={(dirId) => confirmDeleteDirectory(dirId)}
											onMoveFileToDirectory={(fileId, dirId) =>
												moveFileToDirectoryHandler(fileId, dirId)}
											onMoveDirectoryToDirectory={(dirId, targetId) =>
												moveDirectoryHandler(dirId, targetId)}
										/>
									</div>

									{#if fileItemsTotal > 30}
										<div class="shrink-0">
											<Pagination bind:page={currentPage} count={fileItemsTotal} perPage={30} />
										</div>
									{/if}
								{:else}
									<div class="w-full flex flex-col justify-center items-center py-16 flex-1">
										<div class="max-w-sm text-center">
											<div class="flex items-center justify-center w-12 h-12 rounded-2xl bg-gray-100 dark:bg-gray-800 mx-auto mb-3">
												<svg xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" stroke-width="1.5" stroke="currentColor" class="size-6 text-gray-400">
													<path stroke-linecap="round" stroke-linejoin="round" d="M19.5 14.25v-2.625a3.375 3.375 0 0 0-3.375-3.375h-1.5A1.125 1.125 0 0 1 13.5 7.125v-1.5a3.375 3.375 0 0 0-3.375-3.375H8.25m2.25 0H5.625c-.621 0-1.125.504-1.125 1.125v17.25c0 .621.504 1.125 1.125 1.125h12.75c.621 0 1.125-.504 1.125-1.125V11.25a9 9 0 0 0-9-9Z" />
												</svg>
											</div>
											<div class="text-sm font-medium text-gray-500 dark:text-gray-400 mb-1">{$i18n.t('No content found')}</div>
										</div>
									</div>
								{/if}
							</div>
						</div>
					</div>

					{#if selectedFileId !== null}
						<Drawer
							className="h-full"
							show={selectedFileId !== null}
							onClose={() => {
								selectedFileId = null;
								selectedFile = null;
							}}
						>
							<div class="flex flex-col justify-start h-full max-h-full">
								<div class="flex flex-col w-full h-full max-h-full">
									<div class="shrink-0 flex items-center p-3 border-b border-gray-100 dark:border-gray-800">
										<button
											class="flex items-center justify-center w-8 h-8 rounded-lg text-gray-500 hover:text-gray-700 dark:text-gray-400 dark:hover:text-gray-200 hover:bg-gray-100 dark:hover:bg-gray-800 transition mr-2"
											aria-label={$i18n.t('Close')}
											on:click={() => {
												selectedFileId = null;
												selectedFile = null;
											}}
										>
											<ChevronLeft strokeWidth="2.5" />
										</button>

										<div class="flex-1 min-w-0 mr-2">
											<div class="text-sm font-semibold line-clamp-1">
												{selectedFile?.meta?.name}
											</div>
										</div>

										{#if hasOriginalPreview(selectedFile)}
											<button
												class="px-3 py-1.5 mr-2 text-xs font-medium rounded-lg bg-gray-100 hover:bg-gray-200 dark:bg-gray-800 dark:hover:bg-gray-700 text-gray-700 dark:text-gray-200 transition"
												on:click={() => {
													showFilePreviewModal = true;
												}}
											>
												{$i18n.t('Preview')}
											</button>
										{/if}

										{#if knowledge?.write_access}
											<button
												class="px-3 py-1.5 text-xs font-medium rounded-lg bg-emerald-500 hover:bg-emerald-600 text-white transition disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-1.5"
												disabled={isSaving || loadingFileContent}
												on:click={() => {
													updateFileContentHandler();
												}}
											>
												{$i18n.t('Save')}
												{#if isSaving}
													<Spinner className="size-3" />
												{/if}
											</button>
										{/if}
									</div>

									{#if loadingFileContent}
										<div class="flex-1 flex items-center justify-center">
											<Spinner className="size-5" />
										</div>
									{:else}
										{#key selectedFile.id}
											<textarea
												class="w-full h-full text-sm outline-none resize-none px-4 py-3 bg-transparent text-gray-700 dark:text-gray-300"
												bind:value={selectedFileContent}
												disabled={!knowledge?.write_access}
												aria-label={$i18n.t('File content')}
												placeholder={$i18n.t('Add content here')}
											/>
										{/key}
									{/if}
								</div>
							</div>
						</Drawer>
					{/if}
				</div>
			{:else}
				<div class="w-full flex justify-center items-center py-16 flex-1">
					<Spinner className="size-5" />
				</div>
			{/if}
			<div class="shrink-0 h-2.5"></div>
		</div>
	{:else}
		<div class="w-full h-full flex justify-center items-center">
			<Spinner className="size-5" />
		</div>
	{/if}
</div>
