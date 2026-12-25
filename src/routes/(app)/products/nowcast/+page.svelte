<script lang="ts">
	import { getContext } from 'svelte';
	import ProductBrowser from '$lib/components/products/ProductBrowser.svelte';

	const i18n = getContext('i18n');
</script>

<ProductBrowser
	kind="nowcast"
	title={$i18n.t('AI Forecaster Nowcast Alert')}
	emptyText={$i18n.t('No latest nowcast alert product')}
	showHistory={false}
	split
/>
