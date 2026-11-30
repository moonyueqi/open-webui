<script lang="ts">
	import { createEventDispatcher, getContext, tick } from 'svelte';
	import { toast } from 'svelte-sonner';

	import Modal from '$lib/components/common/Modal.svelte';
	import XMark from '$lib/components/icons/XMark.svelte';

	const i18n = getContext('i18n');
	const dispatch = createEventDispatcher();

	export let show = false;

	let name = '';
	let inputElement: HTMLInputElement;

	const init = async () => {
		name = '';
		await tick();
		inputElement?.focus();
	};

	$: if (show) {
		init();
	}

	const submitHandler = () => {
		if (!name.trim()) {
			toast.error($i18n.t('Name is required'));
			return;
		}

		dispatch('submit', { name: name.trim() });
		show = false;
		name = '';
	};
</script>

<Modal size="sm" bind:show>
	<form on:submit|preventDefault={submitHandler}>
		<div class="flex justify-between items-center dark:text-gray-100 px-5 pt-4 pb-2">
			<h3 class="text-base font-semibold">{$i18n.t('New directory')}</h3>
			<button
				class="self-center shrink-0 ml-2"
				type="button"
				aria-label={$i18n.t('Close')}
				on:click={() => (show = false)}
			>
				<XMark className="size-5" />
			</button>
		</div>

		<div class="px-5 pb-2 pt-1">
			<label class="block mb-1.5 text-xs text-gray-500" for="kb-directory-name">
				{$i18n.t('Name')}
			</label>
			<input
				id="kb-directory-name"
				bind:this={inputElement}
				class="w-full rounded-xl py-2 px-3.5 text-sm bg-white dark:bg-gray-900 text-gray-900 dark:text-gray-300 outline-hidden border border-gray-200 dark:border-gray-700 focus:border-gray-400 dark:focus:border-gray-500 focus:ring-0 transition placeholder:text-gray-400 dark:placeholder:text-gray-500"
				type="text"
				maxlength="255"
				bind:value={name}
				placeholder={$i18n.t('Directory name')}
			/>
		</div>

		<div class="flex items-center justify-end px-5 pb-4 pt-2 gap-2">
			<button
				class="px-3.5 py-1.5 text-xs font-medium rounded-lg bg-gray-100 hover:bg-gray-200 text-gray-800 dark:bg-gray-850 dark:hover:bg-gray-800 dark:text-white transition"
				type="button"
				on:click={() => (show = false)}
			>
				{$i18n.t('Cancel')}
			</button>
			<button
				class="px-3.5 py-1.5 text-xs font-medium rounded-lg bg-black hover:bg-gray-900 text-white dark:bg-white dark:text-black dark:hover:bg-gray-100 transition"
				type="submit"
			>
				{$i18n.t('Create')}
			</button>
		</div>
	</form>
</Modal>
