import { describe, expect, it } from 'vitest';
import AddDomainDialog from './AddDomainDialog.vue';

describe('Custom domain routing', () => {
	it('defaults new and unconfigured domains to restricted navigation', () => {
		for (const domain of [undefined, { domain: 'shop.example.com' }]) {
			const form = AddDomainDialog.data.call({ domain });
			expect(form.targetRoute).toBe('');
			expect(form.restrictToTargetRoute).toBe(true);
		}
	});

	it('preserves an explicitly unrestricted route when editing', () => {
		const domain = {
			domain: 'shop.example.com',
			target_route: '/dashboard/online/store',
			restrict_to_target_route: 0,
		};
		const form = AddDomainDialog.data.call({ domain });
		expect(form.targetRoute).toBe(domain.target_route);
		expect(form.restrictToTargetRoute).toBe(false);
		expect(AddDomainDialog.resources.addDomain.call({ domain }).url).toBe(
			'press.api.site.update_domain_route'
		);
	});
});
