<script lang="ts">
	import { getContext } from 'svelte';
	import ProductBrowser from '$lib/components/products/ProductBrowser.svelte';

	const i18n = getContext('i18n');
</script>

<ProductBrowser
	kind="monitor"
	title={$i18n.t('AI Forecaster Live Alert')}
	emptyText={$i18n.t('No latest live alert product')}
	showHistory={false}
/>
