import {computed, defineComponent, h, inject, nextTick, onBeforeUnmount, onMounted, ref, resolveDynamicComponent} from 'vue';
import {createDialogMotion} from './DialogMotion.js';
import {exportMembers} from './csv.js';
import {MemberFocusButton} from './memberFocus.js';
import {memberStoreKey} from './memberStore.js';

let sequence = 0;
const columns = ['关注', '用户', '等级', '邮箱', '上传', '下载', '分享率', '做种数', '体积', '魔力/积分', '最后活动', '状态'];

export default defineComponent({
  name: 'NexusMemberDetails',
  props: {site: String, siteUrl: String, memberKeys: {type: Array, default: () => []}, members: {type: Array, default: () => []}},
  setup(props) {
    const open = ref(false), closing = ref(false), dialog = ref(null), page = ref(1), table = ref(null), media = window.matchMedia('(max-width: 600px)'), mobile = ref(media.matches);
    const motion = createDialogMotion(() => dialog.value?.rootEl);
    let generation = 0, stopped = false;
    async function changeOpen(value) {
      if (!value && (closing.value || !open.value)) return;
      const token = ++generation;
      if (value) {
        closing.value = false; page.value = 1; open.value = true;
        await nextTick();
        if (!stopped && token === generation) motion.enter();
      } else {
        closing.value = true;
        const complete = await motion.leave();
        if (stopped || token !== generation || !complete) return;
        open.value = false;
      }
    }
    async function afterLeave() {
      await nextTick();
      if (!open.value) { motion.reset(); closing.value = false; }
    }
    const store = inject(memberStoreKey, ref({}));
    const members = computed(() => props.memberKeys.length ? props.memberKeys.map(key => store.value[key]).filter(Boolean) : props.members);
    const count = computed(() => props.memberKeys.length || props.members.length);
    const titleId = `nexus-members-title-${++sequence}`, pageSize = 50;
    const pages = computed(() => Math.max(1, Math.ceil(members.value.length / pageSize)));
    const resize = () => { mobile.value = media.matches; };
    onMounted(() => media.addEventListener('change', resize));
    onBeforeUnmount(() => { stopped = true; generation++; motion.stop(); media.removeEventListener('change', resize); });
    const changePage = value => { page.value = value; if (table.value) table.value.scrollTop = 0; };
    function profile(row) {
      try { const url = new URL(row.profile_url || '#', props.siteUrl || location.href); return /^https?:$/.test(url.protocol) ? url.href : '#'; }
      catch (_) { return '#'; }
    }
    function rows() {
      const current = Math.min(page.value, pages.value);
      return members.value.slice((current - 1) * pageSize, current * pageSize).map((row, index) => h('tr', {
        key: `${row.username}-${row.profile_url}-${index}`, class: ['nexus-member-row', `nexus-member-row--${row.account_state || 'active'}`, {'nexus-member-row--warning': row.status_label === '警告'}],
      }, [
        h('td', {class: 'nexus-member-focus-cell'}, [h(MemberFocusButton, {username: row.username})]),
        h('td', [h('a', {href: profile(row), target: '_blank', rel: 'noopener noreferrer'}, row.username || '未知')]),
        ...[row.level, row.email, row.uploaded, row.downloaded, row.ratio, row.seeding, row.seeding_size,
          row.seed_bonus || row.bonus, row.last_seed_report || row.last_seen].map(value => h('td', value == null || value === '' ? '-' : String(value))),
        h('td', [h('span', {class: 'nexus-member-status', 'data-state': row.status_label}, row.status_label || '正常')]),
      ]));
    }
    return () => {
      const Button = resolveDynamicComponent('VBtn'), Dialog = resolveDynamicComponent('VDialog'), Card = resolveDynamicComponent('VCard');
      return h('span', {class: 'nexus-member-details'}, [
        h(Dialog, {ref: dialog, modelValue: open.value, 'onUpdate:modelValue': changeOpen, maxWidth: '1400px', fullscreen: mobile.value,
          scrollable: true, class: 'nexus-members-dialog', 'aria-labelledby': titleId, transition: false, onAfterLeave: afterLeave}, {
          activator: ({props: activate}) => h(Button, {...activate, size: 'small', variant: 'text', color: 'primary', disabled: !count.value,
            appendIcon: 'mdi-chevron-right', 'aria-label': `${props.site}：成员详情`}, {default: () => '详情'}),
          default: () => {
          const current = Math.min(page.value, pages.value);
          return h(Card, {class: 'nexus-members-card'}, {default: () => [
          h('header', {class: 'nexus-members-header'}, [
            h('h3', {id: titleId, title: `${props.site} - 成员详情`}, `${props.site} · 成员详情 (${members.value.length}人)`),
            h(Button, {size: 'small', variant: 'text', prependIcon: 'mdi-download', disabled: !members.value.length,
              'aria-label': '导出本站成员 CSV', onClick: () => exportMembers(members.value, `${props.site}-成员`)}, {default: () => '导出 CSV'}),
            h(Button, {icon: 'mdi-close', variant: 'text', size: 'small', 'aria-label': '关闭成员详情', onClick: () => { if (!closing.value) changeOpen(false); }}),
          ]),
          h('div', {ref: table, class: 'nexus-members-table-scroll', tabindex: 0, 'aria-label': `${props.site}成员列表`}, [
            h('table', {class: 'nexus-members-table'}, [
              h('thead', [h('tr', columns.map((name, index) =>
                h('th', {scope: 'col', class: index === 0 && 'nexus-member-focus-cell'}, name)))]),
              h('tbody', rows()),
            ]),
          ]),
          h('nav', {class: 'nexus-members-pages', 'aria-label': '站点成员分页'}, [
            h('span', {role: 'status'}, `共 ${members.value.length} 人 · 第 ${current} / ${pages.value} 页`),
            h(Button, {size: 'small', variant: 'text', disabled: current <= 1, onClick: () => changePage(current - 1)}, {default: () => '上一页'}),
            h(Button, {size: 'small', variant: 'text', disabled: current >= pages.value, onClick: () => changePage(current + 1)}, {default: () => '下一页'}),
          ]),
        ]}); }}),
      ]);
    };
  },
});
