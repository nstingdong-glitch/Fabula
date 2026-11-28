'use strict';
/* Three consolidated directories under 认知与人格; existing pages own their writes. */
(() => {
  const el = (tag, text, cls) => { const n = document.createElement(tag); if (text !== undefined && text !== null) n.textContent = text; if (cls) n.className = cls; return n; };
  const navigate = id => window.TulpaAdminHome?.navigate(id);
  const click = id => { const node = document.getElementById(id); if (node) { node.click(); return true; } return false; };
  const specs = {
    'personality-hub': {
      title: '人格与关系',
      note: '在这里管理人格卡与成长记忆，查看关系和参与情况。',
      items: [
        { title: '人格卡与版本', note: '原人格卡 · 历史版本 · 会话绑定', dialog: 'open-personas', fallback: 'personas' },
        { title: '形态掷骰', note: '15 种内置 + 高自由度组合 · 群友每日随机 3～4 种 · 按人格卡配权重', page: 'persona-form' },
        { title: '成长记忆', note: '显式偏好 · 可修订 · 可撤回', page: 'evolution' },
        { title: '关系与参与统计', note: '接话率 · 旁观原因 · 关系概览', page: 'participation-stats' },
        { title: '人际情绪', note: '逐人影响 · 锁定 · 解除 · 变化因素', page: 'interpersonal' },
      ],
    },
    'memory-hub': {
      title: '记忆与生活',
      note: '长期事实和角色自己的时间线都在这里；记忆仍按账号、群和人格隔离。',
      items: [
        { title: '记忆管理', note: '已有记忆 · 人工修正 · 来源', dialog: 'open-tulpa', fallback: 'memory' },
        { title: '生活连续性', note: '今日生活切片 · 名字 · 自我记忆 · 休息与提醒', page: 'life' },
      ],
    },
    'participation-hub': {
      title: '接话与情绪',
      note: '先选接话档位；需要时再展开阈值、概率和逐人限制。外部 MCP 骰子收在高级入口，不影响 QQ。',
      items: [
        { title: '接话方式', note: '安静 · 自然 · 活跃三档；高级阈值与概率', page: 'participation' },
        { title: '情绪与修复', note: '当前情绪 · 变化原因 · 修复状态 · 表达习惯', page: 'evolution' },
        { title: '逐人回应限制', note: '权重 · 连续回应上限 · 冷却 · 其他机器人', page: 'objects' },
        { title: '外部 MCP 骰子（高级）', note: '仅外部 MCP · 不影响 QQ', open: () => { if (window.TulpaConsole?.open) window.TulpaConsole.open('dice'); else navigate('emotion'); } },
      ],
    },
  };
  function mount(target, id) {
    const spec = specs[id];
    if (!spec) return null;
    const box = el('section', undefined, 'fp-custom');
    box.id = 'fp-' + id;
    box.append(el('h2', spec.title), el('p', spec.note, 'fp-note'));
    const grid = el('div', undefined, 'ah-grid fp-directory');
    for (const item of spec.items) {
      const button = el('button', undefined, 'ah-entry');
      button.type = 'button';
      button.append(el('b', item.title), el('span', item.note));
      button.onclick = () => {
        if (item.dialog) {
          if (!click(item.dialog) && item.fallback) navigate(item.fallback);
        } else if (item.page) {
          navigate(item.page);
        } else if (item.open) {
          item.open();
        }
      };
      grid.append(button);
    }
    box.append(grid);
    target.append(box);
    return box;
  }
  window.TulpaHubs = { mount };
})();
