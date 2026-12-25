<script lang="ts">
	import { toast } from 'svelte-sonner';
	import { goto } from '$app/navigation';
	import { skills, user } from '$lib/stores';
	import { getContext } from 'svelte';

	const i18n = getContext('i18n');

	import { getSkillById, getSkills, updateSkillById } from '$lib/apis/skills';
	import { page } from '$app/stores';

	import SkillEditor from '$lib/components/workspace/Skills/SkillEditor.svelte';

	let skill: any = null;
	let disabled = false;
	let backHref = '/workspace/skills';

	$: skillId = $page.url.searchParams.get('id');

	// Errors (a version conflict among them) are left to the editor to report.
	const onSubmit = async (_skill) => {
		const updatedSkill = await updateSkillById(localStorage.token, skillId, _skill);

		if (updatedSkill) {
			toast.success($i18n.t('Skill updated successfully'));
			await skills.set(await getSkills(localStorage.token));
		}
		return updatedSkill;
	};

	const loadSkill = async (id: string | null) => {
		skill = null;
		if (!id) {
			goto('/workspace/skills');
			return;
		}

		const _skill = await getSkillById(localStorage.token, id).catch((error) => {
			toast.error(`${error}`);
			return null;
		});
		// The id in the URL may have changed while this was loading.
		if (id !== skillId) return;

		if (_skill) {
			disabled = !(_skill.write_access ?? false);
			backHref = _skill.category_id
				? `/workspace/skills/categories/${_skill.category_id}`
				: '/workspace/skills';
			skill = {
				id: _skill.id,
				name: _skill.name,
				description: _skill.description,
				content: _skill.content,
				version_id: _skill.version_id ?? null,
				meta: _skill.meta,
				is_active: _skill.is_active,
				category_id: _skill.category_id ?? null
			};
		} else {
			goto('/workspace/skills');
		}
	};

	// Also runs when the editor moves on to another skill (saving a draft as a copy).
	$: loadSkill(skillId);
</script>

{#if skill}
	{#key skill.id}
		<SkillEditor
			{skill}
			{onSubmit}
			{disabled}
			{backHref}
			canExport={$user?.role === 'admin' || $user?.permissions?.workspace?.skills}
			edit
		/>
	{/key}
{/if}
