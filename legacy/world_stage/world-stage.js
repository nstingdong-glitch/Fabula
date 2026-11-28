'use strict';
/* 星糖小世界：2D 上帝视角像素沙盒舞台渲染、A* 寻路、昼夜光影与 QQ 宠物式交互。 */
(() => {
  const ZONE_ORDER = ['room_home_01', 'room_2f_01', 'rooftop_01', 'basement_01', 'courtyard_01', 'backyard_01'];
  const ZONE_META = {
    room_home_01: { id: 'room_home_01', short: '1F 客厅', label: '一楼客厅与厨房', map_url: '/ui/world-map-room01.json', default_tile: [8, 6], default_anchor: 'center_rug' },
    room_2f_01: { id: 'room_2f_01', short: '2F 卧室', label: '二楼星空卧室', map_url: '/ui/world-map-room02.json', default_tile: [8, 6], default_anchor: 'center_rug' },
    rooftop_01: { id: 'rooftop_01', short: '屋顶晒台', label: '暖木屋顶晒台', map_url: '/ui/world-map-rooftop01.json', default_tile: [8, 8], default_anchor: 'center_rug' },
    basement_01: { id: 'basement_01', short: '地下室', label: '地下室地窖与发酵坊', map_url: '/ui/world-map-basement01.json', default_tile: [8, 6], default_anchor: 'center_rug' },
    courtyard_01: { id: 'courtyard_01', short: '前院小庭院', label: '星糖之家·前院小庭院', map_url: '/ui/world-map-courtyard01.json', default_tile: [9, 8], default_anchor: 'center_rug' },
    backyard_01: { id: 'backyard_01', short: '后院农耕园', label: '后院·星露谷农耕园', map_url: '/ui/world-map-backyard01.json', default_tile: [10, 8], default_anchor: 'center_rug' },
  };
  const BOOK_TITLES = ['屋檐下的风铃集', '星糖烘焙手记', '小猫观察日记', '晴天喝茶指南'];
  const POLL_MS = 8000;
  const ITEM_NAME_ZH = {
    seed_strawberry: '草莓种子', seed_wheat: '金麦种子', seed_blueberry: '蓝莓种子', seed_pumpkin: '南瓜种子',
    raw_strawberry: '鲜草莓', raw_wheat: '金麦穗', raw_blueberry: '高山蓝莓', raw_pumpkin: '蜜糖南瓜',
    raw_honey: '百花蜂蜜', raw_herb: '花园香草', fresh_milk: '温鲜奶', flour_bag: '精磨面粉',
    fermented_jam: '陈年莓果酱', alpine_cheese: '香草芝士', osmanthus_wine: '桂花蜜酿',
    star_cookie: '星星黄油曲奇', strawberry_pie: '现烤草莓派', honey_pancake: '金麦蜂蜜松饼',
    blueberry_tart: '蓝莓芝士挞', osmanthus_roll: '桂花奶油卷', royal_tea_box: '午后三层甜点礼盒',
  };
  const WALK_SPEED = 3.4; // 格/秒
  const RUN_SPEED = 5.4; // 格/秒
  const WORLD_MODE_KEY = 'fabula-world-interaction-mode';
  // The server publishes the live destinations; these also support offline preview.
  const FACILITY_ANCHORS = {
    pet_cat: ['courtyard_01', 'cat_lawn'],
    water_strawberries: ['courtyard_01', 'strawberry_patch'],
    harvest_strawberries: ['courtyard_01', 'strawberry_patch'],
    shake_osmanthus: ['courtyard_01', 'osmanthus_tree'],
    sun_quilt: ['rooftop_01', 'quilt_rack'], collect_quilt: ['rooftop_01', 'quilt_rack'],
    bake_start: ['room_home_01', 'kitchen_oven'], bake_collect: ['room_home_01', 'kitchen_oven'],
    pick_book: ['room_home_01', 'bookshelf'], ring_windchime: ['courtyard_01', 'wind_chime'],
    play_music: ['room_home_01', 'gramophone'],
    spin_gacha: ['room_home_01', 'gacha_machine'],
    toggle_seasonal_1f: ['room_home_01', 'seasonal_comfort_1f'],
    toggle_lamp_2f: ['room_2f_01', 'bedside_lamp'],
    check_mirror: ['room_2f_01', 'vanity_mirror'],
    ride_swing: ['courtyard_01', 'garden_swing'],
    play_cat_tree: ['courtyard_01', 'cat_tree'],
    watch_lotus_jar: ['courtyard_01', 'lotus_jar'],
    pat_snowman: ['courtyard_01', 'winter_snowman'],
    use_telescope: ['rooftop_01', 'telescope'],
    rooftop_tea: ['rooftop_01', 'rooftop_tea_stand'],
    check_wind_vane: ['rooftop_01', 'wind_vane'],
  };

  const PHASE_LABEL = {
    morning: '晨间微光',
    afternoon: '午后晴朗',
    evening: '傍晚余晖',
    night: '夜间暖灯',
    late_night: '深夜安眠',
  };

  const SFX_MUTED_KEY = 'fabula-world-sfx-muted';
  const DEFAULT_SFX_MANIFEST = {
    pat: '/ui/world-sfx-pat.wav',
    eat: '/ui/world-sfx-eat.wav',
    note: '/ui/world-sfx-note.wav',
    chime: '/ui/world-sfx-chime.wav',
    door: '/ui/world-sfx-door.wav',
    windchime: '/ui/world-sfx-windchime.wav',
    meow: '/ui/world-sfx-meow.wav',
    oven: '/ui/world-sfx-oven.wav',
    water: '/ui/world-sfx-water.wav',
    stairs: '/ui/world-sfx-stairs.wav',
    music: '/ui/world-sfx-music.wav',
    gacha: '/ui/world-sfx-gacha.wav',
    switch: '/ui/world-sfx-switch.wav',
  };

  const AUTONOMY_REASON_LABEL = {
    '': '思考就绪',
    disabled: '已关闭',
    emergency_stop: '急停暂停中',
    paused: '运行时已暂停',
    night_rest: '夜间安睡（零请求）',
    resting: '正在休息中',
    daily_cap: '今日上限已满',
    cooldown: '冷却休息中',
    not_configured: '未配置模型',
    busy: '思考进行中',
    budget: '预算额度已暂停',
    local_preview: '本地离线预览',
  };

  const ANCHOR_LABEL = {
    bed: '柔软小床',
    bookshelf: '原木书墙',
    window_nook: '落地窗软垫',
    wall_poster_slot: '群日报画框',
    tea_bar: '糖果茶吧',
    kitchen_oven: '小厨房和烤箱',
    stairs_up: '上二楼木梯',
    computer_desk: '电脑书桌',
    art_easel: '梗图画架',
    center_rug: '星星地毯',
    door_mat: '玄关门垫',
    skylight: '星空天窗',
    attic_corner: '奶白窗角落',
    ladder_up: '屋顶木梯',
    quilt_rack: '星星棉被晒架',
    rooftop_bench: '暖木长凳',
    house_sign: '星糖之家门牌',
    wind_chime: '屋檐小风铃',
    osmanthus_tree: '金桂树',
    gazebo: '暖木小凉亭',
    yard_tea_table: '晴天小茶桌',
    cat_lawn: '小团子的草坪',
    strawberry_patch: '草莓种植圃',
    mailbox: '庭院木信箱',
    garden_swing: '花园秋千',
    cat_tree: '三层猫爬架',
    lotus_jar: '青花荷花缸',
    winter_snowman: '红围巾小雪人',
    gramophone: '黑胶唱片机',
    cozy_sofa: '软木棉沙发',
    gacha_machine: '糖果扭蛋机',
    seasonal_comfort_1f: '四季居家摆件',
    vanity_mirror: '原木梳妆镜',
    bedside_lamp: '床头暖光夜灯',
    plush_beanbag: '毛绒豆袋角落',
    telescope: '露台天文望远镜',
    rooftop_tea_stand: '露台四季茶桌',
    wind_vane: '屋顶风向标',
    south_gate: '暖木藤蔓院门',
    basement_hatch: '地下室地窖木梯',
    crop_rack: '种子与鲜果木架',
    material_rack: '烘焙与罐装架',
    pastry_rack: '点心陈列柜',
    ferment_barrels: '铜箍橡木发酵桶',
    cheese_rack: '芝士熟成架',
    ledger: '地窖记账木桌',
    east_gate: '前院花拱木门',
    west_gate: '后院农耕木门',
    farm_well: '石砌手摇水井',
    farm_patch_center: '后院 24 格农耕地',
    orchard_trees: '四季果树林',
    beehives: '三座木蜂箱',
    tool_shed: '农具木棚',
    compost_bin: '堆肥木箱',
  };

  const NOTE_SOURCE_LABEL = {
    autonomy: '自主纸条',
    chat_tool: '群聊后留条',
    local: '房间便利贴',
  };

  const WEATHER_ICON = {
    sunny: 'weather_sun',
    partly_cloudy: 'weather_sun',
    cloudy: 'weather_cloud',
    rainy: 'weather_rain',
    stormy: 'weather_rain',
    snowy: 'season_winter',
    foggy: 'weather_cloud',
  };
  const WEATHER_CONDITIONS = [
    ['sunny', '晴朗'],
    ['partly_cloudy', '多云'],
    ['cloudy', '阴天'],
    ['rainy', '小雨'],
    ['stormy', '雷雨'],
    ['snowy', '降雪'],
    ['foggy', '有雾'],
  ];

  const WEATHER_PRESET_CITIES = ['北京', '上海', '广州', '深圳', '杭州', '成都', '武汉', '西安', '东京'];

  const BUBBLE_SOURCE_LABEL = {
    override: '互动回应',
    autonomy: '自主想法',
    rest: '休息中',
    workshop: '梗图灵感',
    heartflow_focus: '群聊专注',
    heartflow_lurk: '群聊旁观',
    need: '小世界提醒',
    daily_slice: '今日生活',
    idle: '房间日常',
    local: '小世界',
  };

  const POSE_FX = {
    sleeping: 'sleep',
    listening_music: 'music',
    drinking_tea: 'steam',
    eating_snack: 'heart',
    typing_chat: 'chat',
    lurking_phone: 'chat',
    drawing_meme: 'star',
    writing_note: 'star',
    leave_note: 'note_unread',
    craving_snack: 'craving_bubble',
    reading_reply: 'heart',
    pondering: 'confused',
    reading: 'star',
    browsing_books: 'bookshelf',
    baking: 'oven',
    stargazing: 'star',
    sunning_quilt: 'quilt',
    watering_plants: 'fresh_strawberry',
    petting_cat: 'cat_paw',
    gazebo_tea: 'osmanthus_tea',
    ringing_chime: 'music',
    shaking_tree: 'osmanthus_tea',
    sitting_rest: 'steam',
    swinging: 'swing',
    warming_hands: 'fireplace',
    peeking_telescope: 'telescope',
    primp_mirror: 'mirror',
    react_happy: 'heart',
    react_shy: 'heart',
    react_smug: 'smug',
    react_confused: 'confused',
  };

  const ACTIVITIES = [
    { id: 'books', zone_id: 'room_home_01', label: '1F · 书墙翻书', anchor_id: 'bookshelf', pose: 'browsing_books', duration_sec: 180, icon: 'bookshelf' },
    { id: 'read', zone_id: 'room_home_01', label: '1F · 落地窗看书', anchor_id: 'window_nook', pose: 'reading', duration_sec: 180, icon: 'star' },
    { id: 'music', zone_id: 'room_home_01', label: '1F · 窗边听歌', anchor_id: 'window_nook', pose: 'listening_music', duration_sec: 180, icon: 'music' },
    { id: 'gramophone', zone_id: 'room_home_01', label: '1F · 唱片机点歌', anchor_id: 'gramophone', pose: 'listening_music', duration_sec: 180, icon: 'gramophone' },
    { id: 'sofa', zone_id: 'room_home_01', label: '1F · 软木棉沙发窝着', anchor_id: 'cozy_sofa', pose: 'sitting_rest', duration_sec: 150, icon: 'steam' },
    { id: 'tea', zone_id: 'room_home_01', label: '1F · 茶吧喝茶', anchor_id: 'tea_bar', pose: 'drinking_tea', duration_sec: 120, icon: 'steam' },
    { id: 'bake', zone_id: 'room_home_01', label: '1F · 守着小烤箱', anchor_id: 'kitchen_oven', pose: 'baking', duration_sec: 150, icon: 'oven' },
    { id: 'note', zone_id: 'room_home_01', label: '1F · 电脑桌写手账', anchor_id: 'computer_desk', pose: 'writing_note', duration_sec: 180, icon: 'chat' },
    { id: 'meme', zone_id: 'room_home_01', label: '1F · 梗图画架创作', anchor_id: 'art_easel', pose: 'drawing_meme', duration_sec: 180, icon: 'smug' },
    { id: 'sleep', zone_id: 'room_2f_01', label: '2F · 柔软小床小睡', anchor_id: 'bed', pose: 'sleeping', duration_sec: 180, icon: 'sleep' },
    { id: 'stargaze', zone_id: 'room_2f_01', label: '2F · 天窗仰望星空', anchor_id: 'skylight', pose: 'stargazing', duration_sec: 180, icon: 'star' },
    { id: 'mirror', zone_id: 'room_2f_01', label: '2F · 梳妆镜理发饰', anchor_id: 'vanity_mirror', pose: 'primp_mirror', duration_sec: 120, icon: 'mirror' },
    { id: 'beanbag', zone_id: 'room_2f_01', label: '2F · 豆袋抱抱兔歇息', anchor_id: 'plush_beanbag', pose: 'sitting_rest', duration_sec: 150, icon: 'heart' },
    { id: 'attic', zone_id: 'room_2f_01', label: '2F · 毛绒角落歇息', anchor_id: 'attic_corner', pose: 'sitting_rest', duration_sec: 120, icon: 'steam' },
    { id: 'quilt', zone_id: 'rooftop_01', label: '屋顶 · 上去晒被子', anchor_id: 'quilt_rack', pose: 'sunning_quilt', duration_sec: 150, icon: 'quilt' },
    { id: 'telescope', zone_id: 'rooftop_01', label: '屋顶 · 望远镜看远处', anchor_id: 'telescope', pose: 'peeking_telescope', duration_sec: 150, icon: 'telescope' },
    { id: 'bench', zone_id: 'rooftop_01', label: '屋顶 · 暖木长凳吹风', anchor_id: 'rooftop_bench', pose: 'sitting_rest', duration_sec: 120, icon: 'steam' },
    { id: 'swing', zone_id: 'courtyard_01', label: '庭院 · 花园秋千晃晃', anchor_id: 'garden_swing', pose: 'swinging', duration_sec: 120, icon: 'swing' },
    { id: 'gazebo', zone_id: 'courtyard_01', label: '庭院 · 小凉亭喝茶', anchor_id: 'gazebo', pose: 'gazebo_tea', duration_sec: 180, icon: 'osmanthus_tea' },
    { id: 'cat', zone_id: 'courtyard_01', label: '庭院 · 草坪陪小团子', anchor_id: 'cat_lawn', pose: 'petting_cat', duration_sec: 120, icon: 'cat_paw' },
    { id: 'berry', zone_id: 'courtyard_01', label: '庭院 · 照料草莓苗', anchor_id: 'strawberry_patch', pose: 'watering_plants', duration_sec: 120, icon: 'fresh_strawberry' },
    { id: 'backyard_farm_stroll', zone_id: 'backyard_01', label: '后院 · 巡视二十四格农田', anchor_id: 'farm_patch_center', pose: 'watering_plants', duration_sec: 120, icon: 'res_food' },
    { id: 'basement_check_cellar', zone_id: 'basement_01', label: '地下室 · 盘点地窖发酵桶', anchor_id: 'ferment_barrels', pose: 'pondering', duration_sec: 120, icon: 'ferment_barrel' },
  ];

  const FALLBACK_ITEMS = [
    { item_id: 'star_candy', name: '星糖专属流心糖', category: 'snack', satiety: 15, hydration: 0, pose: 'eating_snack', anchor_id: 'center_rug' },
    { item_id: 'hot_cocoa', name: '棉花糖热可可', category: 'drink', satiety: 10, hydration: 30, pose: 'drinking_tea', anchor_id: 'tea_bar' },
    { item_id: 'osmanthus_tea', name: '桂花乌龙热茶', category: 'drink', satiety: 5, hydration: 35, pose: 'gazebo_tea', anchor_id: 'tea_bar' },
    { item_id: 'strawberry_pie', name: '现烤草莓派', category: 'snack', satiety: 40, hydration: -5, pose: 'eating_snack', anchor_id: 'tea_bar' },
    { item_id: 'star_cookie', name: '星星黄油曲奇', category: 'snack', satiety: 20, hydration: -5, pose: 'eating_snack', anchor_id: 'center_rug' },
    { item_id: 'fresh_strawberry', name: '庭院现摘鲜草莓', category: 'snack', satiety: 15, hydration: 15, pose: 'eating_snack', anchor_id: 'center_rug' },
    { item_id: 'strawberry_cake', name: '草莓奶油小蛋糕', category: 'snack', satiety: 35, hydration: -5, pose: 'eating_snack', anchor_id: 'tea_bar' },
    { item_id: 'black_tea', name: '蜜桃热红茶', category: 'drink', satiety: 5, hydration: 35, pose: 'drinking_tea', anchor_id: 'tea_bar' },
    { item_id: 'lemon_water', name: '薄荷冰柠檬水', category: 'drink', satiety: 5, hydration: 40, pose: 'drinking_tea', anchor_id: 'tea_bar' },
    { item_id: 'coffee', name: '手冲拿铁咖啡', category: 'drink', satiety: 5, hydration: 25, pose: 'drinking_tea', anchor_id: 'tea_bar' },
    { item_id: 'macaron', name: '蓝白海盐马卡龙', category: 'snack', satiety: 25, hydration: -5, pose: 'eating_snack', anchor_id: 'tea_bar' },
    { item_id: 'pudding', name: '焦糖布丁', category: 'snack', satiety: 25, hydration: 10, pose: 'eating_snack', anchor_id: 'tea_bar' },
  ];

  function localLightingPhase(hour) {
    if (hour >= 7 && hour < 12) return 'morning';
    if (hour >= 12 && hour < 17) return 'afternoon';
    if (hour >= 17 && hour < 21) return 'evening';
    if (hour >= 21 && hour < 24) return 'night';
    return 'late_night';
  }

  function beijingNow(now = new Date()) {
    const text = now.toLocaleTimeString('zh-CN', { hour12: false, hour: '2-digit', minute: '2-digit', timeZone: 'Asia/Shanghai' });
    const hour = Number(text.slice(0, 2)) % 24;
    let month = now.getUTCMonth() + 1;
    try {
      const mStr = now.toLocaleDateString('en-US', { month: 'numeric', timeZone: 'Asia/Shanghai' });
      const parsed = parseInt(String(mStr).replace(/[^\d]/g, ''), 10);
      if (parsed >= 1 && parsed <= 12) month = parsed;
    } catch {}
    return { text, hour, month, phase: localLightingPhase(hour) };
  }

  const SEASONS = ['spring', 'summer', 'autumn', 'winter'];
  const SEASON_LABEL = { spring: '春季', summer: '夏季', autumn: '秋季', winter: '冬季' };
  const SEASON_HINT = { spring: '桃花青团', summer: '竹帘荷花', autumn: '金桂红枫', winter: '红泥暖炉' };
  const SEASON_ICON_CELL = { spring: 'season_spring', summer: 'season_summer', autumn: 'season_autumn', winter: 'season_winter' };
  const SEASON_DESC = {
    spring: '庭院新芽桃花开，微风送瓣；星糖别着春日桃花发卡，露台摆出青团与春茶。',
    summer: '绿荫浓密竹帘垂，夜里庭院流萤飞舞；星糖出门戴上竹编草帽、进屋换清凉蝴蝶发夹，客厅风扇送风。',
    autumn: '满院金桂红枫落叶，屋檐挂晒果干；星糖别着金桂发卡与小领结，露台备好糖炒栗子与热茶。',
    winter: '雪落屋檐篱笆，挂起中式红灯笼、堆起红围巾小雪人；星糖室外戴毛线帽红围巾，进屋烘手烤红泥暖炉。',
  };
  const GACHA_PRIZES_FALLBACK = [
    '桃花酥书签', '金桂玻璃瓶', '小团子橡皮擦', '糖葫芦发绳',
    '荷花小瓷碟', '红枫叶书夹', '星星糖纸', '暖炉小火柴',
    '小风铃挂饰', '青团抱枕扣', '月光玻璃珠', '草莓玻璃弹珠',
  ];

  function seasonFromMonth(month) {
    if (month >= 3 && month <= 5) return 'spring';
    if (month >= 6 && month <= 8) return 'summer';
    if (month >= 9 && month <= 11) return 'autumn';
    return 'winter';
  }

  function seasonInfo(snap) {
    const raw = snap?.season;
    const autoSeason = raw?.auto_season && SEASONS.includes(raw.auto_season)
      ? raw.auto_season
      : seasonFromMonth(beijingNow().month);
    const rawSeason = typeof raw === 'string' ? raw : raw?.season;
    const mode = SEASONS.includes(raw?.mode) ? raw.mode : 'auto';
    const season = SEASONS.includes(rawSeason) ? rawSeason : (mode !== 'auto' ? mode : autoSeason);
    return {
      season,
      season_label: String(raw?.season_label || SEASON_LABEL[season] || '秋季'),
      mode,
      auto_season: autoSeason,
      auto_season_label: String(raw?.auto_season_label || SEASON_LABEL[autoSeason] || '秋季'),
      theme_hint: String(raw?.theme_hint || SEASON_HINT[season] || '金桂红枫'),
    };
  }

  function isNight(phase) {
    return phase === 'night' || phase === 'late_night';
  }

  let previewMoonMinute;
  let previewMoon;
  function moonInfo(snap) {
    if (Number.isFinite(snap.moon?.cycle_fraction)) return snap.moon;
    const minute = Math.floor((snap.server_time ?? Date.now() / 1000) / 60);
    if (minute !== previewMoonMinute) {
      // Same NOAA low-precision calculation as world.py, for offline preview.
      const days = (minute * 60 - 946728000) / 86400;
      const centuries = days / 36525;
      const sin = degrees => Math.sin(degrees * Math.PI / 180);
      const anomaly = 357.528 + 0.9856003 * days;
      const sun = 280.460 + 0.9856474 * days + 1.915 * sin(anomaly) + 0.020 * sin(2 * anomaly);
      const moon = 218.32 + 481267.833 * centuries
        + 6.29 * sin(134.9 + 477198.85 * centuries) - 1.27 * sin(259.2 - 413335.38 * centuries)
        + 0.66 * sin(235.7 + 890534.23 * centuries) + 0.21 * sin(269.9 + 954397.70 * centuries)
        - 0.19 * sin(357.5 + 35999.05 * centuries) - 0.11 * sin(186.6 + 966404.05 * centuries);
      const fraction = (((moon - sun) % 360) + 360) % 360 / 360;
      const labels = ['新月', '娥眉月', '上弦月', '盈凸月', '满月', '亏凸月', '下弦月', '残月'];
      previewMoon = {
        cycle_fraction: fraction,
        illumination: (1 - Math.cos(fraction * 2 * Math.PI)) / 2,
        label: labels[Math.round(fraction * labels.length) % labels.length],
      };
      previewMoonMinute = minute;
    }
    return previewMoon;
  }

  const ZONE_ANCHORS = {
    room_home_01: {
      bookshelf: [3, 3], window_nook: [8, 3], wall_poster_slot: [10, 3], tea_bar: [11, 3],
      kitchen_oven: [13, 3], stairs_up: [12, 6], computer_desk: [4, 8], art_easel: [12, 8],
      center_rug: [8, 6], door_mat: [8, 10], basement_hatch: [2, 9],
      gramophone: [2, 4], cozy_sofa: [2, 5], gacha_machine: [13, 7], seasonal_comfort_1f: [2, 7],
    },
    room_2f_01: {
      bed: [3, 3], skylight: [6, 3], attic_corner: [11, 3], ladder_up: [4, 9],
      center_rug: [8, 6], door_mat: [13, 6],
      vanity_mirror: [2, 5], bedside_lamp: [2, 4], plush_beanbag: [11, 9],
    },
    rooftop_01: {
      quilt_rack: [8, 7], rooftop_bench: [5, 7], center_rug: [8, 8], door_mat: [12, 8],
      telescope: [3, 4], rooftop_tea_stand: [10, 4], wind_vane: [12, 4],
    },
    basement_01: {
      stairs_up: [3, 2], door_mat: [3, 2], crop_rack: [6, 4], material_rack: [10, 4],
      pastry_rack: [13, 4], ferment_barrels: [6, 8], cheese_rack: [11, 8], ledger: [3, 7], center_rug: [8, 6],
    },
    courtyard_01: {
      house_sign: [8, 5], wind_chime: [11, 4], osmanthus_tree: [4, 5], gazebo: [3, 10],
      yard_tea_table: [9, 6], cat_lawn: [9, 10], strawberry_patch: [14, 9],
      center_rug: [9, 8], door_mat: [9, 5], south_gate: [9, 13], west_gate: [1, 8],
      mailbox: [12, 5], garden_swing: [15, 6], cat_tree: [15, 12], lotus_jar: [13, 6], winter_snowman: [4, 12],
    },
    backyard_01: {
      east_gate: [18, 8], door_mat: [18, 8], farm_well: [4, 4], farm_patch_center: [10, 8],
      orchard_trees: [4, 11], beehives: [15, 4], tool_shed: [9, 4], compost_bin: [15, 11], center_rug: [10, 8],
    },
  };

  function resolveZoneAnchor(anchorId, preferredZone = '', fallbackZone = 'room_home_01') {
    if (preferredZone && ZONE_ANCHORS[preferredZone]?.[anchorId]) {
      return { zone_id: preferredZone, anchor_id: anchorId, tile: ZONE_ANCHORS[preferredZone][anchorId] };
    }
    if (fallbackZone && ZONE_ANCHORS[fallbackZone]?.[anchorId]) {
      return { zone_id: fallbackZone, anchor_id: anchorId, tile: ZONE_ANCHORS[fallbackZone][anchorId] };
    }
    for (const zid of ZONE_ORDER) {
      if (ZONE_ANCHORS[zid]?.[anchorId]) {
        return { zone_id: zid, anchor_id: anchorId, tile: ZONE_ANCHORS[zid][anchorId] };
      }
    }
    return { zone_id: 'room_home_01', anchor_id: 'center_rug', tile: [8, 6] };
  }

  function isSunnyDayCondition(condition, phase, enabled = true) {
    return enabled !== false && ['sunny', 'partly_cloudy'].includes(String(condition || 'sunny'))
      && ['morning', 'afternoon', 'evening'].includes(String(phase || 'afternoon'));
  }

  function prefersReducedMotion() {
    try {
      return Boolean(window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches);
    } catch {
      return false;
    }
  }

  function makeFallbackState() {
    const bj = beijingNow();
    const asleep = bj.phase === 'late_night';
    const sunDay = isSunnyDayCondition('sunny', bj.phase, true);
    const autoSeason = seasonFromMonth(bj.month);
    return {
      contract_version: '1.0',
      beijing_time: bj.text,
      lighting_phase: bj.phase,
      season: {
        season: autoSeason,
        season_label: SEASON_LABEL[autoSeason],
        mode: 'auto',
        auto_season: autoSeason,
        auto_season_label: SEASON_LABEL[autoSeason],
        theme_hint: SEASON_HINT[autoSeason],
      },
      zone: asleep ? 'room_2f_01' : 'room_home_01',
      zones: { ...ZONE_META },
      character: {
        name: '星糖',
        zone_id: asleep ? 'room_2f_01' : 'room_home_01',
        anchor_id: asleep ? 'bed' : 'center_rug',
        tile: asleep ? [3, 3] : [8, 6],
        facing: 'down',
        pose: asleep ? 'sleeping' : 'idle_down',
        expression: asleep ? '安睡' : '常态微笑',
        thought_bubble: asleep ? '呼……正在做甜甜的梦（休息中）' : '今天也在星糖之家陪着主人呢。',
        bubble_source: 'local',
        override_remaining_sec: 0,
      },
      stats: {
        mood_primary: '开心',
        mood_score: 84,
        energy_score: 76,
        satiety: 80,
        hydration: 80,
        comfort: 90,
        bond_level: 1,
        bond_exp: 12,
        bond_next_exp: 50,
      },
      current_slice: {
        slot_label: bj.phase === 'morning' ? '晨间' : bj.phase === 'afternoon' ? '午后' : bj.phase === 'evening' ? '傍晚' : '夜间',
        title: '房间小憩',
        activity: '整理围裙口袋里的彩色星星糖',
      },
      items_catalog: FALLBACK_ITEMS.slice(),
      recent_logs: [],
      features: {
        cat: { name: '小团子', mood: asleep ? 'sleeping' : 'rolling', affection: 4, last_pet_at: 0, cooldown_remaining_sec: 0 },
        strawberry: { stage: 2, stage_label: '熟透的红草莓', watered_at: 0, next_at: 0, harvested_total: 1, stock: 2, rainy_watering: false },
        osmanthus: { stock: 2, last_shaken_at: 0, cooldown_remaining_sec: 0 },
        quilt: { sunning: false, started_at: 0, fresh_until: 0, fresh: false, remaining_sec: 0 },
        oven: { item: '', ready: false, ready_at: 0, remaining_sec: 0, extra: false },
        book: { title: BOOK_TITLES[0], page: 12, total_pages: 120, last_read_at: 0 },
        yard_tea_table_out: sunDay,
        lamp_2f_on: true,
        fan_1f_on: false,
        brazier_1f_on: true,
        gacha: { free_remaining: 2, collected_count: 0, recent_prizes: [] },
        mailbox_unread: 1,
        backyard: {
          crops: [
            { crop_id: 'strawberry', name: '四季甜草莓', seed_id: 'seed_strawberry', grow_seconds: 120, yields: { raw_strawberry: 3 }, stage_labels: ['种子', '嫩苗', '开花', '熟透'], desc: '四季都能结果的甜草莓，成熟后能直接烤草莓派、喂小星糖或酿果酱。' },
            { crop_id: 'wheat', name: '金黄香麦', seed_id: 'seed_wheat', grow_seconds: 90, yields: { raw_wheat: 4 }, stage_labels: ['种子', '嫩苗', '抽穗', '金黄成熟'], desc: '松软的金麦穗，烤曲奇、做松饼、酿蜜饮都少不了它。' },
            { crop_id: 'blueberry', name: '高山蓝莓', seed_id: 'seed_blueberry', grow_seconds: 150, yields: { raw_blueberry: 3 }, stage_labels: ['种子', '嫩苗', '开花', '熟透'], desc: '带着冷冽果香的小蓝莓，和香草芝士最搭，也能直接当茶点吃。' },
            { crop_id: 'pumpkin', name: '蜜糖金南瓜', seed_id: 'seed_pumpkin', grow_seconds: 180, yields: { raw_pumpkin: 2 }, stage_labels: ['种子', '嫩苗', '开花', '金黄熟透'], desc: '沉甸甸的蜜糖南瓜，收进地窖格外有成就感。' },
          ],
          plots: Array.from({ length: 24 }, (_, idx) => {
            const slot_id = idx + 1;
            const cId = slot_id <= 2 ? 'strawberry' : (slot_id <= 4 ? 'wheat' : '');
            const stage = slot_id <= 2 ? 1 : (slot_id <= 4 ? 2 : 0);
            return {
              slot_id,
              unlocked: slot_id <= 6,
              crop_id: cId,
              crop_name: cId === 'strawberry' ? '四季甜草莓' : (cId === 'wheat' ? '金黄香麦' : '空地'),
              stage,
              stage_label: ['种子', '嫩苗', '抽穗', '熟透'][stage] || '空地',
              watered: Boolean(cId),
              mature: false,
              remaining_sec: cId ? 60 : 0,
            };
          }),
          unlocked_count: 6,
          planted_count: 4,
          watered_count: 4,
          mature_count: 0,
          sprinkler_active: false,
          honey_cooldown_sec: 0,
          orchard_cooldown_sec: 0,
          compost_cooldown_sec: 0,
          restock_cooldown_sec: 0,
        },
        basement: {
          inventory: { seed_strawberry: 4, seed_wheat: 4, seed_blueberry: 2, seed_pumpkin: 2, raw_strawberry: 3, raw_wheat: 4, raw_honey: 2, raw_herb: 2, fresh_milk: 2, flour_bag: 2, star_cookie: 2 },
          used: 29,
          capacity: 200,
          capacity_max: 1000,
          item_names: { ...ITEM_NAME_ZH },
          treats: [
            { item_id: 'star_cookie', name: '星星黄油曲奇', count: 2, category: 'snack', satiety: 20, hydration: 0, bond_exp: 7 },
            { item_id: 'raw_strawberry', name: '鲜草莓', count: 3, category: 'snack', satiety: 12, hydration: 10, bond_exp: 5 },
            { item_id: 'raw_honey', name: '百花蜂蜜', count: 2, category: 'drink', satiety: 10, hydration: 22, bond_exp: 6 },
          ],
          rack_levels: { crop_rack_stage: 2, material_rack_stage: 2, pastry_rack_stage: 1, ferment_rack_stage: 0 },
          ferment_slots: [1, 2, 3, 4].map(id => ({ barrel_id: id, recipe_id: '', recipe_name: '', status: 'empty', remaining_sec: 0 })),
          ferment_recipes: [
            { recipe_id: 'fermented_jam', name: '陈年莓果酱', duration_sec: 180, input_options: [{ raw_strawberry: 2 }, { raw_blueberry: 2 }], outputs: { fermented_jam: 2 } },
            { recipe_id: 'alpine_cheese', name: '香草芝士', duration_sec: 200, input_options: [{ fresh_milk: 1, raw_herb: 1 }, { raw_wheat: 2, raw_honey: 1 }], outputs: { alpine_cheese: 2 } },
            { recipe_id: 'osmanthus_wine', name: '桂花蜜酿', duration_sec: 240, input_options: [{ raw_honey: 2, raw_wheat: 2 }], outputs: { osmanthus_wine: 2 } },
          ],
          pastry_recipes: [
            { recipe_id: 'star_cookie', name: '星星黄油曲奇', input_options: [{ raw_wheat: 1 }, { flour_bag: 1 }], outputs: { star_cookie: 2 } },
            { recipe_id: 'strawberry_pie', name: '现烤草莓派', input_options: [{ raw_strawberry: 2, raw_wheat: 1 }], outputs: { strawberry_pie: 2 } },
            { recipe_id: 'honey_pancake', name: '金麦蜂蜜松饼', input_options: [{ raw_wheat: 2, raw_honey: 1 }], outputs: { honey_pancake: 2 } },
            { recipe_id: 'blueberry_tart', name: '蓝莓芝士挞', input_options: [{ raw_blueberry: 2, alpine_cheese: 1 }], outputs: { blueberry_tart: 2 } },
            { recipe_id: 'osmanthus_roll', name: '桂花奶油卷', input_options: [{ raw_wheat: 2, osmanthus_wine: 1 }], outputs: { osmanthus_roll: 1 } },
            { recipe_id: 'royal_tea_box', name: '午后三层甜点礼盒', input_options: [{ fermented_jam: 1, strawberry_pie: 1, star_cookie: 1 }], outputs: { royal_tea_box: 1 } },
          ],
        },
      },
      autonomy: {
        settings: { enabled: true, cooldown_minutes: 90, daily_llm_cap: 8, proactive_notes_enabled: true, revision: 1 },
        state: {
          day_key: '',
          llm_calls_today: 0,
          last_tick_at: 0,
          daily_intention: '整理围裙口袋里的彩色星星糖',
          craving_item: 'star_candy',
          craving_until: 0,
        },
        eligible: false,
        reason: 'local_preview',
        enabled: true,
        cooldown_minutes: 90,
        daily_llm_cap: 8,
        proactive_notes_enabled: true,
      },
      unread_notes_count: 1,
      latest_notes: [
        {
          id: 1,
          content: '今天也在小房间里攒了彩色星星糖，主人忙碌的时候也要记得休息呀~',
          anchor_id: 'computer_desk',
          source: 'local',
          created_at: Math.floor(Date.now() / 1000) - 300,
          read_at: 0,
          unread: true,
          reply_text: '',
          replied_at: 0,
        },
      ],
      sfx_manifest: { ...DEFAULT_SFX_MANIFEST },
      weather: {
        enabled: true,
        city_name: '北京',
        condition: 'sunny',
        condition_label: '晴朗',
        temperature_c: 18,
        apparent_c: 17,
        humidity: 46,
        wind_kmh: 8,
        is_day: bj.phase !== 'night' && bj.phase !== 'late_night',
        source: 'preview',
        fetched_at: Math.floor(Date.now() / 1000),
        stale: false,
        error: '',
      },
      _fallback: true,
    };
  }

  function weatherInfo(snap) {
    const raw = snap?.weather || {};
    const phase = snap?.lighting_phase || 'afternoon';
    const condition = String(raw.condition || 'sunny');
    return {
      enabled: raw.enabled !== false,
      city_name: String(raw.city_name || '北京'),
      condition,
      condition_label: String(raw.condition_label || '晴朗'),
      temperature_c: raw.temperature_c ?? null,
      apparent_c: raw.apparent_c ?? null,
      humidity: raw.humidity ?? null,
      wind_kmh: raw.wind_kmh ?? null,
      is_day: raw.is_day !== undefined ? Boolean(raw.is_day) : (phase !== 'night' && phase !== 'late_night'),
      source: String(raw.source || 'default'),
      fetched_at: Number(raw.fetched_at || 0),
      stale: Boolean(raw.stale),
      error: String(raw.error || ''),
    };
  }

  function autonomyInfo(snap) {
    const raw = snap?.autonomy || {};
    const cfg = raw.settings || raw;
    const st = raw.state || {};
    return {
      enabled: cfg.enabled !== undefined ? cfg.enabled !== false : raw.enabled !== false,
      proactive_notes_enabled: cfg.proactive_notes_enabled !== undefined
        ? cfg.proactive_notes_enabled !== false
        : raw.proactive_notes_enabled !== false,
      cooldown_minutes: Number(cfg.cooldown_minutes || raw.cooldown_minutes || 90),
      daily_llm_cap: Number(cfg.daily_llm_cap || raw.daily_llm_cap || 8),
      eligible: Boolean(raw.eligible),
      reason: String(raw.reason || raw.status_reason || ''),
      calls_today: Number(st.llm_calls_today ?? raw.llm_calls_today ?? 0),
      last_tick_at: Number(st.last_tick_at ?? raw.last_tick_at ?? 0),
      daily_intention: String(st.daily_intention ?? raw.daily_intention ?? ''),
      craving_item: String(st.craving_item ?? raw.craving_item ?? ''),
      craving_until: Number(st.craving_until ?? raw.craving_until ?? 0),
    };
  }

  function readMutedFlag() {
    try {
      return localStorage.getItem(SFX_MUTED_KEY) === '1';
    } catch {
      return false;
    }
  }

  function writeMutedFlag(muted) {
    try {
      localStorage.setItem(SFX_MUTED_KEY, muted ? '1' : '0');
    } catch {
      // ignore storage errors
    }
  }

  const el = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (text !== undefined && text !== null) node.textContent = String(text);
    if (cls) node.className = cls;
    return node;
  };

  function pxIcon(name, iconCells, small) {
    if (window.pxIcon) return window.pxIcon(name, small ? 18 : 24, iconCells);
    const span = el('span', '', 'ws-px-icon' + (small ? ' is-sm' : ''));
    span.setAttribute('aria-hidden', 'true');
    const cell = iconCells?.[name];
    if (cell) {
      span.style.backgroundPosition = `-${cell.col * 24}px -${cell.row * 24}px`;
    }
    return span;
  }

  function pixelLabel(node, icon, label, cells) {
    node.classList.add('ws-icon-label');
    const caption = el('span', label);
    if (cells[icon]) node.replaceChildren(pxIcon(icon, cells, true), caption);
    else node.replaceChildren(caption);
    return node;
  }

  function fmtTime(ts) {
    if (!ts) return '刚刚';
    try {
      return new Date(Number(ts) * 1000).toLocaleTimeString('zh-CN', {
        hour12: false, hour: '2-digit', minute: '2-digit', second: '2-digit', timeZone: 'Asia/Shanghai',
      });
    } catch {
      return '—';
    }
  }

  function makeRequestId() {
    if (window.crypto?.randomUUID) return 'world_' + window.crypto.randomUUID().replace(/-/g, '').slice(0, 24);
    return 'world_' + Date.now().toString(36) + Math.random().toString(36).slice(2, 10);
  }

  function isMockMode() {
    return Boolean(window.TulpaAdminHome?.state?.mock);
  }

  function currentGroupId() {
    const groups = window.TulpaAdminHome?.state?.daily?.intent?.reply_groups;
    return Array.isArray(groups) && groups.length ? String(groups[0]) : '';
  }

  async function api(path, method = 'GET', body) {
    const headers = { 'Accept': 'application/json', 'x-tulpa-ui': '1', 'x-chatweave-ui': '1' };
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    const response = await fetch('/api/admin' + path, {
      method,
      cache: 'no-store',
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(15000),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const err = new Error(typeof data.detail === 'string' ? data.detail : `请求未完成（HTTP ${response.status}）`);
      err.status = response.status;
      err.code = data.error_code;
      throw err;
    }
    return data;
  }

  function loadImage(src) {
    return new Promise((resolve, reject) => {
      const img = new Image();
      img.onload = () => resolve(img);
      img.onerror = () => reject(new Error('素材加载失败：' + src));
      img.src = src;
    });
  }

  /* 4 向网格 BFS 最短路径，保证在 16×12 房间网格中平稳走到目标 */
  function findPath(collision, start, goal) {
    if (!Array.isArray(collision) || !collision.length) return [];
    const h = collision.length;
    const w = collision[0].length;
    const [sx, sy] = start;
    let [gx, gy] = goal;
    if (sx === gx && sy === gy) return [];
    const inBounds = (x, y) => x >= 0 && y >= 0 && x < w && y < h;
    if (!inBounds(gx, gy) || collision[gy][gx] !== 0) {
      const neighbors = [[gx, gy + 1], [gx, gy - 1], [gx - 1, gy], [gx + 1, gy]]
        .filter(([nx, ny]) => inBounds(nx, ny) && collision[ny][nx] === 0);
      if (!neighbors.length) return [];
      [gx, gy] = neighbors[0];
    }
    const queue = [[sx, sy]];
    const parent = new Map([[`${sx},${sy}`, null]]);
    const dirs = [[0, 1], [0, -1], [-1, 0], [1, 0]];
    let reached = false;
    while (queue.length) {
      const [cx, cy] = queue.shift();
      if (cx === gx && cy === gy) {
        reached = true;
        break;
      }
      for (const [dx, dy] of dirs) {
        const nx = cx + dx;
        const ny = cy + dy;
        const key = `${nx},${ny}`;
        if (inBounds(nx, ny) && collision[ny][nx] === 0 && !parent.has(key)) {
          parent.set(key, [cx, cy]);
          queue.push([nx, ny]);
        }
      }
    }
    if (!reached) return [];
    const path = [];
    let cur = [gx, gy];
    while (cur && !(cur[0] === sx && cur[1] === sy)) {
      path.push(cur);
      cur = parent.get(`${cur[0]},${cur[1]}`);
    }
    path.reverse();
    return path;
  }

  function createWorldStage() {
    let host = null;
    let root = null;
    let map = null;
    const decorPreviews = new Map();
    let images = null;
    let state = makeFallbackState();
    let shown = false;
    let active = false;
    let activeTray = '';
    let logsOpen = false;
    let busy = false;
    let interactionMode = 'observe';
    try { if (localStorage.getItem(WORLD_MODE_KEY) === 'follow') interactionMode = 'follow'; } catch {}
    let journey = null;
    let motionRevision = 0;
    const modeButtons = {};
    let pollTimer = null;
    let rafId = 0;
    let lastFrameMs = 0;
    let lastFetchAt = 0;
    let resizeObs = null;
    let offlineNote = '';

    // V4 多区域视角与资源缓存
    let viewZoneId = state.character?.zone_id || 'room_home_01';
    let manualViewBrowse = false;
    let zoneLoadToken = 0;
    const mapCache = new Map();
    const imgCache = new Map();
    const zoneButtons = {};

    // 动画与寻路状态
    let curTile = Array.isArray(state.character?.tile) ? [...state.character.tile] : [8, 6];
    let walkQueue = [];
    let stepFrom = null;
    let stepTo = null;
    let stepProgress = 0;
    let walkPose = state.character?.pose || 'idle_down';
    let targetPose = state.character?.pose || 'idle_down';
    let targetAnchor = state.character?.anchor_id || 'center_rug';
    let initializedPos = false;
    let localOverride = null; // 本地探索/离线兜底动作
    let hoveredTarget = null;
    let particles = [];
    let osmanthusPetals = [];
    let lastAmbientSeason = '';
    let lastAmbientZone = '';
    let ringWindChimeUntil = 0;
    let musicPlayingUntil = 0;
    let catNpc = {
      tile: [10, 10], px: 336, py: 346, queue: [], stepFrom: null, stepTo: null,
      progress: 0, pose: 'rolling', nextMoveAt: 0, happyUntil: 0,
    };
    let floatingPopups = [];
    let camZoom = 1;
    let camX = 0;
    let camY = 0;
    let pointerDragState = null;
    let suppressNextCanvasClick = false;
    let boardWidth = 512;
    let boardHeight = 384;
    let sfxMuted = readMutedFlag();
    let audioUnlocked = false;
    const audioCache = new Map();
    let hasLoadedServerSnapshot = false;
    let knownTopNoteId = 0;
    let knownLastTickAt = 0;

    // DOM 引用
    let hudStats, hudName, hudBond, hudTime, weatherBtn, seasonBtn, autonomyBtn, offlineBadge, notesBtn, notesBadge, sfxBtn, logBtn;
    let gardenBar, gardenStatsEl, gardenActEl, stageControlsEl;
    let zoneBar, zoneTabsEl, zoneMetaEl, wishBar;
    let viewport, board, canvas, ctx, overlay, bubbleEl, hoverEl, toastEl, logDrawer, logList;
    let trayEl, dockStatus, llmCheckbox, patBtns = {}, feedBtn, actBtn, facilityBtn, decorBtn;
    let toastTimer = null;

    function showStatus(text, isError = false, toast = false) {
      if (dockStatus) dockStatus.textContent = text;
      if (!toastEl || (!isError && !toast)) return;
      toastEl.textContent = text;
      toastEl.classList.toggle('is-error', Boolean(isError));
      toastEl.hidden = false;
      clearTimeout(toastTimer);
      toastTimer = setTimeout(() => {
        if (toastEl) toastEl.hidden = true;
      }, 2600);
    }

    function portalHitBox(portal, T) {
      if (Array.isArray(portal?.hit_rect_px) && portal.hit_rect_px.length === 4) {
        return portal.hit_rect_px;
      }
      const px = (portal?.tile?.[0] || 0) * T;
      const py = (portal?.tile?.[1] || 0) * T;
      return [px - 4, py - 12, T + 8, T + 16];
    }

    function canvasDims() {
      const T = map?.tile_size || 32;
      const defaultCols = (viewZoneId === 'courtyard_01' || viewZoneId === 'backyard_01') ? 20 : 16;
      const defaultRows = (viewZoneId === 'courtyard_01' || viewZoneId === 'backyard_01') ? 15 : 12;
      const w = (map?.width_tiles || defaultCols) * T;
      const h = (map?.height_tiles || defaultRows) * T;
      return { w, h, T };
    }

    function backyardInfo(snap = state) {
      return snap?.features?.backyard || makeFallbackState().features.backyard;
    }

    function basementInfo(snap = state) {
      return snap?.features?.basement || makeFallbackState().features.basement;
    }

    function addFloatingPopup(x, y, text, color = '#ffe082') {
      if (!text) return;
      floatingPopups.push({ x, y, text: String(text), color, age: 0, ttl: 2.0 });
      if (floatingPopups.length > 24) floatingPopups.splice(0, floatingPopups.length - 24);
    }

    function applyBoardTransform() {
      if (!board) return;
      const maxPanX = Math.max(0, ((boardWidth * camZoom) - Math.max(240, (viewport?.clientWidth || boardWidth) - 20)) / 2 + 120);
      const maxPanY = Math.max(0, ((boardHeight * camZoom) - Math.max(180, (viewport?.clientHeight || boardHeight) - 16)) / 2 + 90);
      camX = Math.max(-maxPanX, Math.min(maxPanX, camX));
      camY = Math.max(-maxPanY, Math.min(maxPanY, camY));
      if (camZoom === 1 && camX === 0 && camY === 0) {
        board.style.transform = '';
      } else {
        board.style.transform = `translate(${camX.toFixed(1)}px, ${camY.toFixed(1)}px) scale(${camZoom.toFixed(3)})`;
      }
      board.classList.toggle('is-pannable', camZoom > 1.02);
    }

    function resetCamera() {
      camZoom = 1;
      camX = 0;
      camY = 0;
      applyBoardTransform();
    }

    function adjustZoom(delta, focusPt) {
      const nextZoom = Math.max(1, Math.min(2.2, Math.round((camZoom + delta) * 100) / 100));
      if (nextZoom === camZoom) return;
      camZoom = nextZoom;
      if (camZoom === 1) {
        camX = 0;
        camY = 0;
      }
      applyBoardTransform();
    }


    function cachedImage(src) {
      if (!src) return Promise.resolve(null);
      if (!imgCache.has(src)) {
        imgCache.set(src, loadImage(src).catch(err => {
          imgCache.delete(src);
          throw err;
        }));
      }
      return imgCache.get(src);
    }

    function buildDom() {
      root = el('section', undefined, 'ws-root');
      root.id = 'world-stage-root';
      root.setAttribute('aria-label', '星糖的小世界像素沙盒');
      root.addEventListener('pointerdown', () => { audioUnlocked = true; }, { passive: true });
      root.addEventListener('keydown', () => { audioUnlocked = true; }, { passive: true });

      // 1. 顶部 QQ 宠物 HUD
      const hud = el('header', undefined, 'ws-hud');
      const left = el('div', undefined, 'ws-hud-left');
      hudName = el('span', undefined, 'ws-name-badge');
      hudBond = el('span', undefined, 'ws-bond-pill');
      hudTime = el('span', undefined, 'ws-time-pill');
      weatherBtn = el('button', undefined, 'ws-pill-btn ws-weather-pill');
      weatherBtn.type = 'button';
      weatherBtn.title = '查看或切换现实同步天气城市';
      weatherBtn.onclick = () => {
        audioUnlocked = true;
        openWeatherModal();
      };
      seasonBtn = el('button', undefined, 'ws-pill-btn ws-season-pill');
      seasonBtn.type = 'button';
      seasonBtn.title = '查看或切换春夏秋冬四季变化';
      seasonBtn.onclick = () => {
        audioUnlocked = true;
        openSeasonModal();
      };
      autonomyBtn = el('button', undefined, 'ws-pill-btn ws-autonomy-pill');
      autonomyBtn.type = 'button';
      autonomyBtn.title = '查看或配置星糖的自主生活开关与思考频次';
      autonomyBtn.onclick = () => {
        audioUnlocked = true;
        openAutonomyModal();
      };
      offlineBadge = el('span', '离线预览', 'ws-offline-tag');
      offlineBadge.hidden = true;
      left.append(hudName, hudBond, hudTime, weatherBtn, seasonBtn, autonomyBtn, offlineBadge);

      hudStats = el('div', undefined, 'ws-stats');

      const right = el('div', undefined, 'ws-hud-right');
      notesBtn = el('button', undefined, 'ws-pill-btn');
      notesBtn.type = 'button';
      notesBtn.title = '打开星糖留下的桌面便利贴与回信记录';
      notesBadge = el('span', '0', 'ws-badge-count');
      notesBadge.hidden = true;
      notesBtn.append(el('span', '小纸条'), notesBadge);
      notesBtn.onclick = () => {
        audioUnlocked = true;
        openNotesModal();
      };
      sfxBtn = el('button', undefined, 'ws-pill-btn ws-sfx-btn');
      sfxBtn.type = 'button';
      sfxBtn.onclick = () => {
        audioUnlocked = true;
        sfxMuted = !sfxMuted;
        writeMutedFlag(sfxMuted);
        renderHud();
      };
      logBtn = el('button', '小世界动态', 'ws-pill-btn');
      logBtn.type = 'button';
      logBtn.setAttribute('aria-expanded', 'false');
      logBtn.onclick = () => {
        logsOpen = !logsOpen;
        logDrawer.hidden = !logsOpen;
        logBtn.setAttribute('aria-expanded', String(logsOpen));
      };
      right.append(notesBtn, sfxBtn, logBtn);

      hud.append(left, hudStats, right);

      // 1.2 后院农耕与地下室地窖快捷通栏（仅在后院与地下室视图展开）
      gardenBar = el('div', undefined, 'ws-garden-bar');
      gardenBar.setAttribute('aria-label', '后院与地窖快捷概览');
      gardenBar.hidden = true;
      gardenStatsEl = el('div', undefined, 'ws-garden-stats');
      gardenActEl = el('div', undefined, 'ws-garden-actions');
      gardenBar.append(gardenStatsEl, gardenActEl);

      // 1.5 V4/V8 七区域楼层与庄园城池切换条
      zoneBar = el('nav', undefined, 'ws-zone-bar');
      zoneBar.setAttribute('aria-label', '星糖之家楼层与庭院切换');
      zoneTabsEl = el('div', undefined, 'ws-zone-tabs');
      for (const zid of ZONE_ORDER) {
        const meta = ZONE_META[zid];
        const btn = el('button', undefined, 'ws-zone-btn');
        btn.type = 'button';
        btn.dataset.zoneId = zid;
        btn.title = meta.label;
        const dot = el('span', '', 'ws-zone-dot');
        dot.hidden = true;
        btn.append(dot, el('span', meta.short));
        btn.onclick = () => {
          audioUnlocked = true;
          void browseZone(zid);
        };
        zoneButtons[zid] = btn;
        zoneTabsEl.append(btn);
      }
      zoneMetaEl = el('div', undefined, 'ws-zone-meta');
      const modeGroup = el('div', undefined, 'ws-mode-group');
      modeGroup.setAttribute('role', 'group');
      modeGroup.setAttribute('aria-label', '小世界互动模式');
      for (const [mode, label] of [['observe', '观察模式'], ['follow', '点击跟随']]) {
        const button = el('button', label, 'ws-mode-btn');
        button.type = 'button';
        button.onclick = () => setInteractionMode(mode);
        modeButtons[mode] = button;
        modeGroup.append(button);
      }
      zoneBar.append(zoneTabsEl, modeGroup, zoneMetaEl);

      wishBar = el('div', undefined, 'ws-wish-bar');
      wishBar.hidden = true;

      // 2. 中央 Canvas 舞台
      viewport = el('div', undefined, 'ws-viewport');
      board = el('div', undefined, 'ws-board');
      canvas = el('canvas', undefined, 'ws-canvas');
      canvas.width = 512;
      canvas.height = 384;
      canvas.setAttribute('aria-label', '星糖的小世界像素沙盒画布，点击家具、猫猫或星糖可互动');
      ctx = canvas.getContext('2d');

      overlay = el('div', undefined, 'ws-overlay');
      bubbleEl = el('button', undefined, 'ws-bubble');
      bubbleEl.type = 'button';
      bubbleEl.hidden = true;
      bubbleEl.onclick = () => openBubbleDialog();
      hoverEl = el('div', undefined, 'ws-hover-tag');
      hoverEl.hidden = true;
      toastEl = el('div', undefined, 'ws-toast');
      toastEl.setAttribute('aria-live', 'polite');
      toastEl.hidden = true;
      overlay.append(bubbleEl, hoverEl, toastEl);
      board.append(canvas, overlay);

      logDrawer = el('aside', undefined, 'ws-log-drawer');
      logDrawer.hidden = true;
      logDrawer.setAttribute('aria-label', '房间近期动态');
      const logHead = el('div', undefined, 'ws-log-head');
      const closeLog = el('button', '收起', 'ws-pill-btn');
      closeLog.type = 'button';
      closeLog.onclick = () => {
        logsOpen = false;
        logDrawer.hidden = true;
        logBtn.setAttribute('aria-expanded', 'false');
      };
      logHead.append(el('span', '小世界动态'), closeLog);
      logList = el('div', undefined, 'ws-log-list');
      logDrawer.append(logHead, logList);

      viewport.append(board, logDrawer);

      // V8 左侧施工队列与人才悬浮面板（仅城池视图展示）

      // V8 右下角镜头缩放与三态罗盘
      stageControlsEl = el('div', undefined, 'ws-stage-controls');
      const camGroup = el('div', undefined, 'ws-cam-group');
      camGroup.setAttribute('aria-label', '画布视角缩放控制');
      const zoomOutBtn = el('button', '－', 'ws-cam-btn');
      zoomOutBtn.type = 'button';
      zoomOutBtn.title = '缩小视野';
      zoomOutBtn.onclick = () => adjustZoom(-0.25);
      const zoomResetBtn = el('button', '100%', 'ws-cam-btn');
      zoomResetBtn.type = 'button';
      zoomResetBtn.title = '重置镜头适应屏幕';
      zoomResetBtn.onclick = () => resetCamera();
      const zoomInBtn = el('button', '＋', 'ws-cam-btn');
      zoomInBtn.type = 'button';
      zoomInBtn.title = '放大特写查看像素细节';
      zoomInBtn.onclick = () => adjustZoom(0.25);
      camGroup.append(zoomOutBtn, zoomResetBtn, zoomInBtn);

      stageControlsEl.addEventListener('pointerdown', e => e.stopPropagation());
      stageControlsEl.addEventListener('pointerup', e => e.stopPropagation());
      stageControlsEl.append(camGroup);
      board.append(stageControlsEl);

      // 3. 底部互动 Dock 栏
      const dockWrap = el('footer', undefined, 'ws-dock-wrap');
      trayEl = el('div', undefined, 'ws-tray');
      trayEl.hidden = true;

      const dock = el('div', undefined, 'ws-dock');
      const g1 = el('div', undefined, 'ws-dock-group');
      for (const [part, label] of [['head', '摸摸头'], ['hand', '牵牵手'], ['trunk', '戳戳脸']]) {
        const b = el('button', label, 'ws-dock-btn');
        b.type = 'button';
        b.onclick = () => doInteract(part);
        patBtns[part] = b;
        g1.append(b);
      }
      const llmLabel = el('label', undefined, 'ws-llm-toggle');
      llmLabel.title = '默认零额度本地台词；勾选后可消耗 1 次轻量模型调用生成互动台词';
      llmCheckbox = el('input');
      llmCheckbox.type = 'checkbox';
      llmLabel.append(llmCheckbox, el('span', '深度回应'));
      g1.append(llmLabel);

      const g2 = el('div', undefined, 'ws-dock-group');
      feedBtn = el('button', '投喂茶点', 'ws-dock-btn');
      feedBtn.type = 'button';
      feedBtn.setAttribute('aria-expanded', 'false');
      feedBtn.onclick = () => toggleTray('feed');

      actBtn = el('button', '房间活动', 'ws-dock-btn');
      actBtn.type = 'button';
      actBtn.setAttribute('aria-expanded', 'false');
      actBtn.onclick = () => toggleTray('activity');

      facilityBtn = el('button', '家园互动', 'ws-dock-btn');
      facilityBtn.type = 'button';
      facilityBtn.setAttribute('aria-expanded', 'false');
      facilityBtn.onclick = () => toggleTray('facility');

      decorBtn = el('button', '纪念品', 'ws-dock-btn');
      decorBtn.type = 'button';
      decorBtn.setAttribute('aria-expanded', 'false');
      decorBtn.onclick = () => toggleTray('decor');

      g2.append(feedBtn, actBtn, facilityBtn, decorBtn);
      dockStatus = el('span', interactionMode === 'observe' ? '点击家具查看，星糖继续自己的活动。' : '点击目标，星糖会跑过去互动。', 'ws-status-line');
      dockStatus.setAttribute('role', 'status');
      dock.append(g1, g2, dockStatus);
      dockWrap.append(trayEl, dock);

      root.append(hud, gardenBar, zoneBar, wishBar, viewport, dockWrap);

      // 画布交互监听 + 2D 引擎拖拽平移与滚轮缩放
      canvas.addEventListener('pointerdown', e => {
        if (e.button !== 0 && e.pointerType === 'mouse') return;
        pointerDragState = {
          id: e.pointerId,
          startX: e.clientX,
          startY: e.clientY,
          origCamX: camX,
          origCamY: camY,
          dragged: false,
        };
      });
      canvas.addEventListener('pointermove', e => {
        if (pointerDragState && pointerDragState.id === e.pointerId) {
          const dx = e.clientX - pointerDragState.startX;
          const dy = e.clientY - pointerDragState.startY;
          if (!pointerDragState.dragged && camZoom > 1.02 && Math.hypot(dx, dy) > 6) {
            pointerDragState.dragged = true;
            board?.classList.add('is-dragging');
            try { canvas.setPointerCapture?.(e.pointerId); } catch {}
          }
          if (pointerDragState.dragged) {
            camX = pointerDragState.origCamX + dx;
            camY = pointerDragState.origCamY + dy;
            applyBoardTransform();
            hoverEl.hidden = true;
            return;
          }
        }
        onCanvasMove(e);
      });
      const finishPointerDrag = e => {
        if (!pointerDragState || pointerDragState.id !== e.pointerId) return;
        if (pointerDragState.dragged) {
          suppressNextCanvasClick = true;
          board?.classList.remove('is-dragging');
          try { canvas.releasePointerCapture?.(e.pointerId); } catch {}
        }
        pointerDragState = null;
      };
      canvas.addEventListener('pointerup', finishPointerDrag);
      canvas.addEventListener('pointercancel', finishPointerDrag);
      canvas.addEventListener('wheel', e => {
        if (!e.ctrlKey && camZoom <= 1) return;
        e.preventDefault();
        adjustZoom(e.deltaY < 0 ? 0.2 : -0.2);
      }, { passive: false });
      canvas.addEventListener('pointerleave', () => { hoveredTarget = null; hoverEl.hidden = true; canvas.style.cursor = 'default'; });
      canvas.addEventListener('click', onCanvasClick);

      if (typeof ResizeObserver === 'function') {
        resizeObs = new ResizeObserver(fitBoard);
        resizeObs.observe(viewport);
      }
    }

    function fitBoard() {
      if (!viewport || !board) return;
      const { w, h } = canvasDims();
      const vw = Math.max(240, viewport.clientWidth - 20);
      const vh = Math.max(180, viewport.clientHeight - 16);
      const scale = Math.min(vw / w, vh / h);
      boardWidth = Math.max(240, Math.floor(w * scale));
      boardHeight = Math.max(180, Math.floor(h * scale));
      board.style.width = boardWidth + 'px';
      board.style.height = boardHeight + 'px';
      applyBoardTransform();
      updateOverlayPosition();
    }

    function iconCells() {
      return map?.assets?.icon_cells || {};
    }

    function setBusy(on, note) {
      busy = on;
      Object.values(patBtns).forEach(b => { b.disabled = on || interactionMode === 'observe'; });
      if (note) dockStatus.textContent = note;
    }

    function updateModeControls() {
      root.dataset.interactionMode = interactionMode;
      for (const [mode, button] of Object.entries(modeButtons)) {
        button.setAttribute('aria-pressed', String(mode === interactionMode));
      }
      Object.values(patBtns).forEach(b => { b.disabled = busy || interactionMode === 'observe'; });
      if (llmCheckbox) llmCheckbox.disabled = interactionMode === 'observe';
    }

    function setInteractionMode(mode) {
      if (mode === interactionMode) return;
      interactionMode = mode;
      try { localStorage.setItem(WORLD_MODE_KEY, mode); } catch {}
      if (mode === 'observe') {
        manualViewBrowse = true;
        cancelJourney();
      }
      renderHud();
      if (activeTray) renderTray(activeTray);
      showStatus(mode === 'observe' ? '点击家具查看，星糖继续自己的活动。' : '点击目标，星糖会跑过去互动。');
    }

    function playSfx(kind) {
      if (sfxMuted || !audioUnlocked || !shown || !active || document.hidden) return false;
      const manifest = state?.sfx_manifest;
      const url = manifest && Object.prototype.hasOwnProperty.call(manifest, kind)
        ? manifest[kind]
        : DEFAULT_SFX_MANIFEST[kind];
      if (!url || typeof Audio !== 'function') return false;
      try {
        let audio = audioCache.get(url);
        if (!audio) {
          audio = new Audio(url);
          audio.preload = 'auto';
          audio.volume = 0.55;
          audioCache.set(url, audio);
        }
        audio.currentTime = 0;
        const p = audio.play();
        if (p && typeof p.catch === 'function') p.catch(() => {});
        return true;
      } catch {
        return false;
      }
    }

    function syncServerTransitions(snap) {
      const notes = Array.isArray(snap?.latest_notes) ? snap.latest_notes : [];
      const topId = notes.reduce((maxId, n) => {
        const nid = Number(n?.id || 0);
        return n?.unread !== false && nid > maxId ? nid : maxId;
      }, 0);
      const tickAt = Number(snap?.autonomy?.state?.last_tick_at || 0);
      if (!hasLoadedServerSnapshot) {
        hasLoadedServerSnapshot = true;
        knownTopNoteId = topId;
        knownLastTickAt = tickAt;
        return { newNote: false, newTick: false };
      }
      const newNote = topId > knownTopNoteId;
      const newTick = tickAt > knownLastTickAt;
      if (topId > knownTopNoteId) knownTopNoteId = topId;
      if (tickAt > knownLastTickAt) knownLastTickAt = tickAt;
      return { newNote, newTick };
    }

    function currentCharZone() {
      return String(effectiveState().character?.zone_id || state.zone || 'room_home_01');
    }

    function syncDerivedFeaturesFromWeather() {
      const w = weatherInfo(state);
      const phase = state.lighting_phase || 'afternoon';
      if (!state.features) state.features = makeFallbackState().features;
      state.features.yard_tea_table_out = isSunnyDayCondition(w.condition, phase, w.enabled);
      if (state.features.strawberry) {
        state.features.strawberry.rainy_watering = w.enabled && (w.condition === 'rainy' || w.condition === 'stormy');
      }
    }

    function safeNowSec() {
      return (typeof performance !== 'undefined' && typeof performance.now === 'function' ? performance.now() : Date.now()) / 1000;
    }

    function seedAmbientParticles(zoneId, season) {
      osmanthusPetals.length = 0;
      lastAmbientSeason = season;
      lastAmbientZone = zoneId;
      if (zoneId !== 'courtyard_01' && zoneId !== 'rooftop_01' && zoneId !== 'backyard_01') return;
      const maxW = (zoneId === 'courtyard_01' || zoneId === 'backyard_01') ? 620 : 490;
      const count = season === 'winter' ? 22 : 14;
      for (let i = 0; i < count; i++) {
        let x = 24 + ((i * 53) % maxW);
        let y = 70 + ((i * 37) % 310);
        if (season === 'autumn' && zoneId === 'courtyard_01' && i < 8) {
          x = 42 + ((i * 19) % 86);
          y = 78 + ((i * 23) % 72);
        }
        osmanthusPetals.push({
          x,
          y,
          vx: season === 'winter' ? (i % 2 === 0 ? 4 : -3) : (season === 'summer' ? 0 : 4 + (i % 3) * 2),
          vy: season === 'summer' ? -3 : (season === 'winter' ? 14 + (i % 4) * 3 : 11 + (i % 4) * 3),
          phase: i * 0.7,
          kind: season === 'autumn' && (i >= 8 || zoneId !== 'courtyard_01') ? 'leaf' : season,
          burst: false,
          age: 0,
          ttl: 999,
        });
      }
    }

    function initZoneAmbient(nextMap, zoneId) {
      if (zoneId === 'courtyard_01') {
        const spec = nextMap?.npcs?.cat;
        const defTile = Array.isArray(spec?.default_tile) ? spec.default_tile : [10, 10];
        const T = nextMap?.tile_size || 32;
        const [fx, fy] = nextMap?.assets?.tile_foot_px || [16, 26];
        catNpc.tile = [...defTile];
        catNpc.px = defTile[0] * T + fx;
        catNpc.py = defTile[1] * T + fy;
        catNpc.queue = [];
        catNpc.stepFrom = null;
        catNpc.stepTo = null;
        catNpc.progress = 0;
        catNpc.pose = state.features?.cat?.mood || 'rolling';
        catNpc.nextMoveAt = safeNowSec() + 2.5;
      }
      seedAmbientParticles(zoneId, seasonInfo(state).season);
    }

    async function readZoneMap(targetId) {
      let loadedMap = mapCache.get(targetId);
      if (!loadedMap) {
        const mapUrl = state?.zones?.[targetId]?.map_asset || ZONE_META[targetId].map_url;
        const res = await fetch(mapUrl, { cache: 'no-store', signal: AbortSignal.timeout(15000) });
        if (!res.ok) throw new Error('地图文件加载失败（HTTP ' + res.status + '）');
        loadedMap = await res.json();
        mapCache.set(targetId, loadedMap);
      }
      return loadedMap;
    }

    async function ensureZoneAssets(zoneId, { snapToTile = false } = {}) {
      const targetId = ZONE_META[zoneId] ? zoneId : 'room_home_01';
      const myToken = ++zoneLoadToken;
      const loadedMap = await readZoneMap(targetId);

      const a = loadedMap.assets || {};
      const catUrl = loadedMap.npcs?.cat?.sprite || '';
      const [tileset, props, character, icons, catImg, nightSky, moon, accessories] = await Promise.all([
        cachedImage(a.tileset),
        cachedImage(a.props),
        cachedImage(a.character),
        cachedImage(a.icons),
        cachedImage(catUrl),
        cachedImage(a.night_sky).catch(() => null),
        cachedImage(a.moon?.sprite).catch(() => null),
        cachedImage(a.accessories).catch(() => null),
      ]);

      if (myToken !== zoneLoadToken) return;
      const zoneChanged = map?.zone_id !== targetId;
      map = loadedMap;
      images = { tileset, props, character, icons, cat: catImg, nightSky, moon, accessories };
      viewZoneId = targetId;
      if (zoneChanged) {
        floatingPopups.length = 0;
        particles.length = 0;
        resetCamera();
      }

      const { w, h } = canvasDims();
      if (canvas && (canvas.width !== w || canvas.height !== h)) {
        canvas.width = w;
        canvas.height = h;
      }
      hoveredTarget = null;
      if (hoverEl) hoverEl.hidden = true;
      initZoneAmbient(loadedMap, targetId);

      if (snapToTile && currentCharZone() === targetId) {
        const ch = effectiveState().character || {};
        curTile = Array.isArray(ch.tile) && ch.tile.length === 2
          ? [Number(ch.tile[0]), Number(ch.tile[1])]
          : (loadedMap.anchors?.[ch.anchor_id]?.tile || ZONE_META[targetId].default_tile);
        walkQueue = [];
        stepFrom = null;
        stepTo = null;
        stepProgress = 0;
        walkPose = ch.pose || 'idle_down';
        initializedPos = true;
      }

      fitBoard();
      renderHud();
    }

    async function switchViewZone(zoneId, opts = {}) {
      const targetId = ZONE_META[zoneId] ? zoneId : 'room_home_01';
      try {
        await ensureZoneAssets(targetId, opts);
      } catch (err) {
        if (dockStatus) dockStatus.textContent = err.message;
      }
    }

    async function browseZone(zoneId) {
      cancelJourney();
      manualViewBrowse = zoneId !== currentCharZone();
      await switchViewZone(zoneId);
    }

    function unreadNoteTarget() {
      const unreadCount = Number(state?.unread_notes_count || 0);
      if (unreadCount <= 0) return null;
      const notes = Array.isArray(state?.latest_notes) ? state.latest_notes : [];
      const firstUnread = notes.find(n => n && n.unread !== false) || notes[0];
      const anchor = String(firstUnread?.anchor_id || 'computer_desk');
      const noteZone = anchor === 'bed' ? 'room_2f_01' : 'room_home_01';
      if (viewZoneId !== noteZone) return null;
      const pos = anchor === 'tea_bar'
        ? { x: 344, y: 44 }
        : anchor === 'bed'
          ? { x: 64, y: 54 }
          : { x: 76, y: 304 };
      return { ...pos, anchor_id: anchor, unreadCount };
    }

    function spawnParticles(kind, px, py) {
      const count = 5;
      for (let i = 0; i < count; i++) {
        particles.push({
          kind,
          x: px + (Math.random() - 0.5) * 26,
          y: py - 24 + (Math.random() - 0.5) * 10,
          vx: (Math.random() - 0.5) * 18,
          vy: -22 - Math.random() * 18,
          age: 0,
          ttl: 0.9 + Math.random() * 0.25,
        });
      }
    }

    function burstOsmanthusPetals() {
      if (viewZoneId !== 'courtyard_01') return;
      for (let i = 0; i < 14; i++) {
        osmanthusPetals.push({
          x: 40 + Math.random() * 88,
          y: 74 + Math.random() * 54,
          vx: (Math.random() - 0.25) * 22,
          vy: 16 + Math.random() * 18,
          phase: Math.random() * Math.PI * 2,
          burst: true,
          age: 0,
          ttl: 1.8 + Math.random() * 0.8,
        });
      }
    }

    function currentTileFeet(tile) {
      const T = map?.tile_size || 32;
      const [fx, fy] = map?.assets?.tile_foot_px || [16, 26];
      return [tile[0] * T + fx, tile[1] * T + fy];
    }

    function currentDrawAnchor() {
      if (stepFrom && stepTo) {
        const [x0, y0] = currentTileFeet(stepFrom);
        const [x1, y1] = currentTileFeet(stepTo);
        const t = Math.min(1, Math.max(0, stepProgress));
        const x = x0 + (x1 - x0) * t;
        const y = y0 + (y1 - y0) * t;
        return { x, y, sortY: y, pose: walkPose, walking: true };
      }
      const [x, y] = currentTileFeet(curTile);
      // 睡觉与二楼天窗看星时平滑贴合床垫/观星软垫中心
      if (!walkQueue.length && targetAnchor === 'bed' && targetPose === 'sleeping') {
        return { x: 60, y: 99, sortY: 125, pose: 'sleeping', walking: false };
      }
      if (!walkQueue.length && viewZoneId === 'room_2f_01' && targetAnchor === 'skylight' && targetPose === 'stargazing') {
        return { x: 224, y: 88, sortY: 96, pose: 'stargazing', walking: false };
      }
      return { x, y, sortY: y, pose: targetPose, walking: false };
    }

    let lastCharZone = currentCharZone();

    function applyTargetFromState(snap, instant) {
      const ch = snap?.character || {};
      const charZone = String(ch.zone_id || snap?.zone || 'room_home_01');
      const nextTile = Array.isArray(ch.tile) && ch.tile.length === 2
        ? [Number(ch.tile[0]), Number(ch.tile[1])]
        : (resolveZoneAnchor(ch.anchor_id || 'center_rug', charZone).tile);
      const nextPose = String(ch.pose || 'idle_down');
      const nextAnchor = String(ch.anchor_id || 'center_rug');
      const zoneChanged = charZone !== lastCharZone;
      lastCharZone = charZone;
      targetPose = nextPose;
      targetAnchor = nextAnchor;

      if (zoneChanged && !manualViewBrowse && !journey && charZone !== viewZoneId) {
        curTile = nextTile;
        walkQueue = [];
        stepFrom = null;
        stepTo = null;
        stepProgress = 0;
        walkPose = nextPose;
        initializedPos = true;
        void switchViewZone(charZone, { snapToTile: true });
        return;
      }

      if (!initializedPos || instant || zoneChanged || !map?.collision || viewZoneId !== charZone) {
        curTile = nextTile;
        walkQueue = [];
        stepFrom = null;
        stepTo = null;
        stepProgress = 0;
        initializedPos = true;
        return;
      }

      const activeGoal = walkQueue.length ? walkQueue[walkQueue.length - 1] : (stepTo || curTile);
      if (activeGoal[0] === nextTile[0] && activeGoal[1] === nextTile[1]) {
        return;
      }
      const origin = stepTo || curTile;
      const path = findPath(map.collision, origin, nextTile);
      if (path.length) {
        walkQueue = path;
      } else if (!stepTo) {
        curTile = nextTile;
      }
    }

    function effectiveState() {
      if (!localOverride || Date.now() > localOverride.until) {
        localOverride = null;
        return state;
      }
      return {
        ...state,
        character: {
          ...state.character,
          ...localOverride.character,
        },
      };
    }

    function renderZoneBar() {
      if (!zoneBar) return;
      const charZone = currentCharZone();
      for (const zid of ZONE_ORDER) {
        const btn = zoneButtons[zid];
        if (!btn) continue;
        const viewing = viewZoneId === zid;
        const hasChar = charZone === zid;
        btn.classList.toggle('is-viewing', viewing);
        btn.classList.toggle('has-char', hasChar);
        btn.setAttribute('aria-pressed', String(viewing));
        const dot = btn.firstChild;
        if (dot) dot.hidden = !hasChar;
      }

      zoneMetaEl.replaceChildren();
      const feat = state.features || {};
      if (viewZoneId !== charZone) {
        const locMeta = ZONE_META[charZone] || ZONE_META.room_home_01;
        const hint = el('span', `星糖在 ${locMeta.short}`, 'ws-zone-badge');
        const jumpBtn = el('button', '去找星糖', 'ws-zone-jump');
        jumpBtn.type = 'button';
        jumpBtn.onclick = () => {
          audioUnlocked = true;
          manualViewBrowse = false;
          void switchViewZone(charZone, { snapToTile: true });
        };
        zoneMetaEl.append(hint, jumpBtn);
      } else {
        zoneMetaEl.append(el('span', ZONE_META[viewZoneId]?.label || '一楼客厅', 'ws-zone-badge'));
      }

      if (feat.oven?.item) {
        const oText = feat.oven.ready ? '烤箱：点心已出炉！' : `烤箱烘焙中 ${feat.oven.remaining_sec || 0}s`;
        zoneMetaEl.append(el('span', oText, 'ws-zone-badge'));
      }
      if (feat.quilt?.sunning) {
        zoneMetaEl.append(el('span', '屋顶正晒被子', 'ws-zone-badge'));
      } else if (feat.quilt?.fresh) {
        zoneMetaEl.append(el('span', '棉被暖蓬蓬', 'ws-zone-badge'));
      }
      if (feat.cat) {
        zoneMetaEl.append(el('span', `${feat.cat.name || '小团子'} · 亲密 ${feat.cat.affection ?? 0}`, 'ws-zone-badge'));
      }
    }

    async function runWorldPost(endpoint, payload, fallbackSfx = 'chime', mockFn) {
      audioUnlocked = true;
      if (isMockMode() || state._fallback) {
        const res = mockFn ? mockFn() : { ok: true, line: '模拟操作已完成~', sfx: fallbackSfx };
        playSfx(res?.sfx || fallbackSfx);
        renderHud();
        if (res?.line) showStatus(res.line, false, true);
        return res;
      }
      const res = await api(endpoint, 'POST', { ...payload, group_id: currentGroupId() });
      if (res?.state) {
        applyActionSnapshot(res.state);
        syncServerTransitions(state);
        applyTargetFromState(state, false);
      }
      playSfx(res?.sfx || fallbackSfx);
      renderHud();
      if (res?.line) showStatus(res.line, false, true);
      return res;
    }

    function simulateMockBackyard(payload) {
      const by = backyardInfo(state);
      const bm = basementInfo(state);
      bm.inventory = bm.inventory || {};
      const inv = bm.inventory;
      const act = payload.action;
      let line = '农耕操作完成~';
      let sfx = 'water';
      const syncBackyardCounts = () => {
        by.unlocked_count = by.plots.filter(p => p.unlocked).length;
        by.planted_count = by.plots.filter(p => p.crop_id).length;
        by.watered_count = by.plots.filter(p => p.crop_id && p.watered && p.stage < 3).length;
        by.mature_count = by.plots.filter(p => p.stage >= 3).length;
        bm.used = Object.values(inv).reduce((sum, n) => sum + Math.max(0, Number(n || 0)), 0);
      };
      if (act === 'till') {
        const slot = by.plots.find(p => p.slot_id === payload.slot_id);
        if (slot && !slot.unlocked) {
          slot.unlocked = true;
          line = `把第 ${slot.slot_id} 块田垄翻松啦~`;
        }
      } else if (act === 'unlock_all_starter') {
        by.plots.forEach(p => { p.unlocked = true; });
        line = '后院 24 块田垄全部整理完毕~';
      } else if (act === 'plant') {
        const crop = by.crops.find(c => c.crop_id === payload.crop_id) || by.crops[0];
        const slot = by.plots.find(p => p.slot_id === payload.slot_id);
        if (slot && slot.unlocked && !slot.crop_id) {
          inv[crop.seed_id] = Math.max(0, (inv[crop.seed_id] || 1) - 1);
          slot.crop_id = crop.crop_id;
          slot.crop_name = crop.name;
          slot.stage = 0;
          slot.stage_label = '种子';
          slot.watered = Boolean(by.sprinkler_active);
          slot.mature = false;
          line = `播下了${crop.name}种子~`;
          sfx = 'note';
        }
      } else if (act === 'water' || act === 'water_all') {
        for (const p of by.plots) {
          if (act === 'water_all' ? (p.crop_id && p.stage < 3) : p.slot_id === payload.slot_id) {
            p.watered = true;
            p.stage = Math.min(3, (p.stage || 0) + 1);
            p.mature = p.stage >= 3;
            p.stage_label = p.mature ? '熟透' : '开花';
          }
        }
        line = '浇灌清凉井水，作物长势喜人~';
      } else if (act === 'toggle_sprinkler') {
        by.sprinkler_active = !by.sprinkler_active;
        if (by.sprinkler_active) {
          by.plots.forEach(p => { if (p.crop_id && p.stage < 3) p.watered = true; });
          line = '咔哒！发条洒水器开启自动洒水~';
          sfx = 'water';
        } else {
          line = '发条洒水器先歇一歇啦~';
          sfx = 'switch';
        }
      } else if (act === 'collect_honey') {
        inv.raw_honey = (inv.raw_honey || 0) + 2;
        line = '从三座木蜂箱取出了百花蜂蜜 +2~';
        sfx = 'gacha';
      } else if (act === 'shake_orchard') {
        inv.raw_strawberry = (inv.raw_strawberry || 0) + 2;
        inv.raw_herb = (inv.raw_herb || 0) + 2;
        inv.fresh_milk = (inv.fresh_milk || 0) + 1;
        line = '摇晃四季果树，收获了鲜果、香草与温鲜奶~';
        sfx = 'windchime';
      } else if (act === 'restock_seeds') {
        ['seed_strawberry', 'seed_wheat', 'seed_blueberry', 'seed_pumpkin'].forEach(k => {
          inv[k] = Math.max(4, inv[k] || 0);
        });
        line = '在农具木棚补齐了田园种子~';
        sfx = 'note';
      } else if (act === 'compost_boost') {
        by.plots.forEach(p => {
          if (p.crop_id && p.stage < 3) {
            p.watered = true;
            p.stage = Math.min(3, p.stage + 1);
            p.mature = p.stage >= 3;
            p.stage_label = p.mature ? '熟透' : '开花';
          }
        });
        line = '撒了堆肥木箱的有机暖肥，幼苗蹭蹭往上蹿~';
      } else if (act === 'harvest' || act === 'harvest_all') {
        let count = 0;
        for (const p of by.plots) {
          if (p.stage >= 3 && (act === 'harvest_all' || p.slot_id === payload.slot_id)) {
            const rawKey = 'raw_' + (p.crop_id || 'strawberry');
            inv[rawKey] = (inv[rawKey] || 0) + 3;
            inv['seed_' + (p.crop_id || 'strawberry')] = (inv['seed_' + (p.crop_id || 'strawberry')] || 0) + 1;
            p.crop_id = ''; p.crop_name = '空地'; p.stage = 0; p.stage_label = '空地'; p.watered = false; p.mature = false;
            count += 1;
          }
        }
        line = `收获了 ${count} 块田垄送进地下室地窖~`;
        sfx = 'eat';
      } else if (act === 'ferment_start') {
        const barrel = (bm.ferment_slots || []).find(b => b.status === 'empty');
        const recipe = (bm.ferment_recipes || []).find(r => r.recipe_id === payload.recipe_id);
        if (barrel && recipe) {
          barrel.recipe_id = recipe.recipe_id;
          barrel.recipe_name = recipe.name;
          barrel.status = 'ready';
          barrel.remaining_sec = 0;
          line = `在橡木桶中酿造【${recipe.name}】完成~`;
          sfx = 'chime';
        }
      } else if (act === 'ferment_collect') {
        for (const b of bm.ferment_slots || []) {
          if (b.status === 'ready') {
            inv[b.recipe_id] = (inv[b.recipe_id] || 0) + 2;
            b.recipe_id = ''; b.recipe_name = ''; b.status = 'empty'; b.remaining_sec = 0;
          }
        }
        line = '打开橡木桶取出香浓特产存入货架~';
        sfx = 'eat';
      } else if (act === 'craft_pastry') {
        const rid = payload.recipe_id || 'star_cookie';
        inv[rid] = (inv[rid] || 0) + 2;
        line = `烘焙出 2 份${ITEM_NAME_ZH[rid] || rid}存入地下室展示柜~`;
        sfx = 'oven';
      } else if (act === 'serve_treat') {
        const tid = payload.recipe_id || 'star_cookie';
        inv[tid] = Math.max(0, (inv[tid] || 1) - 1);
        state.stats.satiety = Math.min(100, (state.stats.satiety || 70) + 22);
        state.stats.bond_exp = (state.stats.bond_exp || 0) + 8;
        line = `享用了家里现做的${ITEM_NAME_ZH[tid] || tid}，幸福感满满~`;
        sfx = 'eat';
      } else if (act === 'upgrade_basement') {
        bm.capacity = Math.min(1000, (bm.capacity || 200) + 100);
        line = `加装原木货架后地窖扩容到 ${bm.capacity} 格啦~`;
        sfx = 'gacha';
      }
      syncBackyardCounts();
      return { ok: true, accepted: true, line, sfx, state };
    }

    function renderGardenBar() {
      if (!gardenBar || !gardenStatsEl || !gardenActEl) return;
      const show = viewZoneId === 'backyard_01' || viewZoneId === 'basement_01';
      gardenBar.hidden = !show;
      if (!show) return;
      const cells = iconCells();
      const by = backyardInfo(state);
      const bm = basementInfo(state);
      gardenStatsEl.replaceChildren();
      gardenActEl.replaceChildren();

      const mkPill = (icon, label, val) => {
        const pill = el('span', undefined, 'ws-garden-pill');
        pill.append(pxIcon(icon in cells ? icon : 'res_food', cells, true), el('span', label), el('strong', String(val)));
        return pill;
      };
      const mkBtn = (icon, txt, primary, fn) => {
        const b = pixelLabel(el('button', undefined, 'ws-garden-btn' + (primary ? ' is-primary' : '')), icon, txt, cells);
        b.type = 'button';
        b.onclick = fn;
        return b;
      };

      if (viewZoneId === 'backyard_01') {
        const plots = by.plots || [];
        const unlockedCnt = plots.filter(p => p.unlocked).length;
        const matureCnt = plots.filter(p => p.stage >= 3).length;
        const growCnt = plots.filter(p => p.crop_id && p.stage < 3).length;
        gardenStatsEl.append(
          mkPill('strawberry', '已开垦', `${unlockedCnt}/24`),
          mkPill('watering_can', '生长中', growCnt),
          mkPill('res_food', '可收获', matureCnt),
          mkPill('hydration', '洒水器', by.sprinkler_active ? '开启中' : '休眠')
        );
        gardenActEl.append(
          mkBtn('hydration', '全部浇水', false, () => void runWorldPost('/world/manor/backyard', { action: 'water_all' }, 'water', () => simulateMockBackyard({ action: 'water_all' }))),
          mkBtn('equip_basket', '全部收获', matureCnt > 0, () => void runWorldPost('/world/manor/backyard', { action: 'harvest_all' }, 'eat', () => simulateMockBackyard({ action: 'harvest_all' }))),
          mkBtn('hydration', by.sprinkler_active ? '关闭洒水器' : '开洒水器', false, () => void runWorldPost('/world/manor/backyard', { action: 'toggle_sprinkler' }, 'water', () => simulateMockBackyard({ action: 'toggle_sprinkler' }))),
          mkBtn('map', '24格菜园总览', true, () => openBackyardPlotModal(1))
        );
      } else {
        const slots = bm.ferment_slots || [];
        const readyCnt = slots.filter(b => b.status === 'ready').length;
        const activeCnt = slots.filter(b => b.status === 'fermenting' || b.status === 'ready').length;
        const treatCnt = (bm.treats || []).reduce((sum, x) => sum + Number(x.count || 0), 0);
        gardenStatsEl.append(
          mkPill('ferment_barrel', '地窖仓储', `${bm.used ?? 0}/${bm.capacity || 200}`),
          mkPill('ferment_barrel', '发酵桶', `${activeCnt}/4 (${readyCnt}熟)`),
          mkPill('star_cookie', '手作茶点', treatCnt)
        );
        if (readyCnt > 0) {
          gardenActEl.append(mkBtn('ferment_barrel', '收获发酵桶', true, () => void runWorldPost('/world/manor/backyard', { action: 'ferment_collect' }, 'eat', () => simulateMockBackyard({ action: 'ferment_collect' }))));
        }
        gardenActEl.append(mkBtn('ferment_barrel', '管理地窖与投喂', readyCnt === 0, () => openBasementModal()));
      }
    }

    function renderHud() {
      if (!root || !hudName) return;
      updateModeControls();
      const snap = effectiveState();
      syncDecorPreviews(snap);
      const ch = snap.character || {};
      const st = snap.stats || {};
      const sl = snap.current_slice || {};
      const cells = iconCells();

      hudName.replaceChildren(pxIcon('star', cells, true), el('span', ch.name || '星糖'));

      const level = st.bond_level ?? 1;
      const exp = st.bond_exp ?? 0;
      const nextExp = Math.max(50, st.bond_next_exp ?? 50);
      const prevFloor = Math.max(0, nextExp - 50);
      const pct = Math.min(100, Math.max(4, Math.round(((exp - prevFloor) / Math.max(1, nextExp - prevFloor)) * 100)));
      const bondBar = el('span', undefined, 'ws-bond-bar');
      const bondFill = el('span', undefined, 'ws-bond-fill');
      bondFill.style.width = pct + '%';
      bondBar.append(bondFill);
      hudBond.replaceChildren(pxIcon('bond_level', cells, true), el('span', `Lv.${level}`), bondBar);
      hudBond.title = `羁绊经验 ${exp} / ${nextExp}`;

      const phaseText = PHASE_LABEL[snap.lighting_phase] || '日常';
      const sliceText = sl.slot_label ? `${sl.slot_label}${sl.title ? '·' + sl.title : ''}` : phaseText;
      hudTime.replaceChildren(
        pxIcon('day_cycle', cells, true),
        el('span', `${snap.beijing_time || '--:--'} · ${sliceText}`)
      );
      const moon = isNight(snap.lighting_phase) && map?.assets?.moon ? moonInfo(snap) : null;
      hudTime.title = moon ? `北京时间 · ${moon.label} · 月面照亮 ${Math.round(moon.illumination * 100)}%` : '北京时间';

      const w = weatherInfo(snap);
      const wIcon = w.enabled ? (WEATHER_ICON[w.condition] || 'weather_sun') : 'weather_cloud';
      const tempText = w.enabled && w.temperature_c !== null && w.temperature_c !== undefined
        ? ` ${Math.round(Number(w.temperature_c))}℃`
        : '';
      weatherBtn.className = 'ws-pill-btn ws-weather-pill' + (w.enabled ? ' is-' + w.condition : ' is-off');
      pixelLabel(weatherBtn, wIcon, w.enabled
        ? `${w.city_name} · ${w.condition_label}${tempText}`
        : `${w.city_name} · 天气已关`, cells);
      weatherBtn.title = w.enabled
        ? `现实天气同步（${w.city_name} ${w.condition_label}${tempText}${w.error ? ' · 上次刷新失败：' + w.error : ''}）`
        : '现实天气同步已关闭（点击配置城市或开启）';

      const s = seasonInfo(snap);
      if (seasonBtn) {
        seasonBtn.className = `ws-pill-btn ws-season-pill is-${s.season}${s.mode !== 'auto' ? ' is-manual' : ''}`;
        seasonBtn.title = `当前季节：${s.season_label}（${s.theme_hint}）· ${s.mode === 'auto' ? '跟随现实月份' : '手动预览中'}（点击切换四季）`;
        seasonBtn.replaceChildren(
          pxIcon(SEASON_ICON_CELL[s.season] || 'season_autumn', cells, true),
          el('span', `${s.season_label}${s.mode !== 'auto' ? '·预览' : ''}`)
        );
      }

      const auto = autonomyInfo(snap);
      const autoReasonText = AUTONOMY_REASON_LABEL[auto.reason] || auto.reason || '准备就绪';
      autonomyBtn.classList.toggle('is-off', !auto.enabled);
      autonomyBtn.classList.toggle('is-blocked', auto.enabled && Boolean(auto.reason) && !['cooldown', 'busy', 'local_preview'].includes(auto.reason));
      autonomyBtn.title = `自主生活：${autoReasonText}（点击配置开关或手动思考）`;
      autonomyBtn.replaceChildren(
        pxIcon('autonomy_on', cells, true),
        el('span', auto.enabled ? `自主 ${auto.calls_today}/${auto.daily_llm_cap}` : '自主已关')
      );

      renderGardenBar();

      const unreadCount = Number(snap.unread_notes_count || 0);
      notesBadge.textContent = unreadCount > 99 ? '99+' : String(unreadCount);
      notesBadge.hidden = unreadCount <= 0;

      sfxBtn.setAttribute('aria-pressed', String(sfxMuted));
      sfxBtn.setAttribute('aria-label', sfxMuted ? '开启小世界音效' : '静音小世界音效');
      sfxBtn.title = sfxMuted ? '当前已静音，点击开启 8-bit 音效' : '当前已开启音效，点击静音';
      sfxBtn.replaceChildren(
        pxIcon(sfxMuted ? 'sfx_mute' : 'sfx_on', cells, true),
        el('span', sfxMuted ? '静音' : '音效')
      );

      const mock = isMockMode();
      offlineBadge.hidden = !(mock || snap._fallback || offlineNote);
      offlineBadge.textContent = mock ? '模拟预览' : (offlineNote || '离线预览');

      renderZoneBar();

      wishBar.replaceChildren();
      if (auto.daily_intention) {
        const tag = el('span', undefined, 'ws-wish-tag');
        tag.append(pxIcon('autonomy_on', cells, true), el('span', '今日打算：' + auto.daily_intention));
        wishBar.append(tag);
      }
      if (auto.craving_item) {
        const catalog = Array.isArray(snap.items_catalog) && snap.items_catalog.length ? snap.items_catalog : FALLBACK_ITEMS;
        const craveItem = catalog.find(item => item.item_id === auto.craving_item);
        if (craveItem) {
          const craveBtn = el('button', undefined, 'ws-wish-craving-btn');
          craveBtn.type = 'button';
          craveBtn.title = '打开投喂栏投喂心愿茶点，可获得双倍羁绊经验';
          craveBtn.append(
            pxIcon('craving_bubble', cells, true),
            pxIcon(craveItem.item_id, cells, true),
            el('span', `想吃 ${craveItem.name}（双倍羁绊）`)
          );
          craveBtn.onclick = () => {
            audioUnlocked = true;
            if (activeTray !== 'feed') toggleTray('feed');
          };
          wishBar.append(craveBtn);
        }
      }
      wishBar.hidden = wishBar.children.length === 0;

      const bars = [
        ['mood', '心情', st.mood_score ?? 80, st.mood_primary || '平静'],
        ['energy', '活力', st.energy_score ?? 75, `${Math.round(st.energy_score ?? 75)}%`],
        ['satiety', '茶点', st.satiety ?? 80, `${Math.round(st.satiety ?? 80)}%`],
        ['hydration', '茶水', st.hydration ?? 80, `${Math.round(st.hydration ?? 80)}%`],
      ];
      hudStats.replaceChildren();
      for (const [kind, label, val, sub] of bars) {
        const box = el('div', undefined, 'ws-stat');
        const meta = el('div', undefined, 'ws-stat-meta');
        const lbl = el('div', undefined, 'ws-stat-label');
        lbl.append(el('span', label), el('strong', sub));
        const bar = el('div', undefined, 'ws-bar');
        const fill = el('span', undefined, 'ws-bar-fill');
        fill.dataset.kind = kind;
        fill.style.width = Math.max(0, Math.min(100, Number(val) || 0)) + '%';
        bar.append(fill);
        meta.append(lbl, bar);
        box.append(pxIcon(kind, cells, true), meta);
        hudStats.append(box);
      }

      renderLogs(snap.recent_logs || []);
      updateBubbleText(snap);
      if (activeTray && trayEl && !trayEl.hidden) {
        renderTray(activeTray);
      }
    }

    function syncDecorPreviews(snap) {
      if (!map?.slots) {
        decorPreviews.clear();
        return;
      }
      for (const slotId of ['wall_poster_slot', 'easel_meme_slot']) {
        const url = snap.decors?.find(item => item.slot_id === slotId)?.preview_url;
        if (!url || !/^\/api\/admin\/daily\/(?:poster-image\/|sticker-original\?)/.test(url)) {
          decorPreviews.delete(slotId);
          continue;
        }
        if (decorPreviews.get(slotId)?.url === url) continue;
        const preview = { url, image: null };
        decorPreviews.set(slotId, preview);
        void loadImage(url).then(image => { preview.image = image; }).catch(() => {});
      }
    }

    function drawPropDecor(prop, snap) {
      for (const [slotId, spec] of Object.entries(map.slots || {})) {
        if (prop.prop_id !== spec.prop_id) continue;
        const [x, y, w, h] = spec.dest_rect;
        if (slotId === 'desk_notebook_slot' && snap.latest_notes?.length) {
          ctx.fillStyle = '#fff1d2';
          ctx.fillRect(x, y, w, h);
          ctx.fillStyle = '#a97568';
          ctx.fillRect(x + 2, y + 1, w - 4, 1);
          ctx.fillRect(x + 2, y + 3, w - 7, 1);
        }
        const image = decorPreviews.get(slotId)?.image;
        if (!image?.naturalWidth || !image.naturalHeight) continue;
        const scale = Math.min(w / image.naturalWidth, h / image.naturalHeight);
        const width = Math.max(1, Math.round(image.naturalWidth * scale));
        const height = Math.max(1, Math.round(image.naturalHeight * scale));
        ctx.fillStyle = '#f5dfbf';
        ctx.fillRect(x, y, w, h);
        ctx.drawImage(image, x + Math.floor((w - width) / 2), y + Math.floor((h - height) / 2), width, height);
      }
    }

    function renderLogs(logs) {
      logList.replaceChildren();
      if (!logs.length) {
        logList.append(el('p', '暂时还没有小世界互动记录，试着投喂或摸摸星糖吧~', 'ws-log-item'));
        return;
      }
      for (const item of logs.slice(0, 15)) {
        const row = el('div', undefined, 'ws-log-item');
        row.append(el('div', item.summary || '房间活动'), el('div', fmtTime(item.at), 'ws-log-time'));
        logList.append(row);
      }
    }

    function updateBubbleText(snap) {
      const ch = snap.character || {};
      const charZone = String(ch.zone_id || 'room_home_01');
      const text = String(ch.thought_bubble || '').trim();
      if (!text || viewZoneId !== charZone) {
        bubbleEl.hidden = true;
        return;
      }
      const src = BUBBLE_SOURCE_LABEL[ch.bubble_source] || '小世界';
      bubbleEl.replaceChildren(
        el('span', text.length > 54 ? text.slice(0, 54) + '…' : text),
        el('span', src, 'ws-bubble-source')
      );
      bubbleEl.hidden = false;
      updateOverlayPosition();
    }

    function updateOverlayPosition() {
      if (!bubbleEl || bubbleEl.hidden) return;
      const { w, h } = canvasDims();
      const anchor = currentDrawAnchor();
      const leftPct = Math.max(20, Math.min(80, (anchor.x / w) * 100));
      const below = anchor.y < h * 0.40;
      bubbleEl.classList.toggle('is-below', below);
      const topPct = below
        ? Math.max(12, Math.min(82, ((anchor.y + 14) / h) * 100))
        : Math.max(24, Math.min(84, ((anchor.y - 46) / h) * 100));
      bubbleEl.style.left = leftPct.toFixed(2) + '%';
      bubbleEl.style.top = topPct.toFixed(2) + '%';
    }

    function toggleTray(name) {
      activeTray = activeTray === name ? '' : name;
      feedBtn.setAttribute('aria-expanded', String(activeTray === 'feed'));
      actBtn.setAttribute('aria-expanded', String(activeTray === 'activity'));
      facilityBtn.setAttribute('aria-expanded', String(activeTray === 'facility'));
      decorBtn.setAttribute('aria-expanded', String(activeTray === 'decor'));
      if (!activeTray) {
        trayEl.hidden = true;
        return;
      }
      renderTray(activeTray);
      trayEl.hidden = false;
    }

    function renderTray(name) {
      trayEl.replaceChildren();
      const cells = iconCells();
      if (name === 'feed') {
        const items = Array.isArray(state.items_catalog) && state.items_catalog.length ? state.items_catalog : FALLBACK_ITEMS;
        const cravingId = autonomyInfo(state).craving_item;
        // 优先置顶此刻想吃的心愿茶点，其次是 star_candy
        const weight = item => (item.item_id === cravingId ? 2 : item.item_id === 'star_candy' ? 1 : 0);
        const sorted = [...items].sort((a, b) => weight(b) - weight(a));
        for (const item of sorted) {
          const isCraving = Boolean(cravingId && item.item_id === cravingId);
          const isFeatured = item.item_id === 'star_candy';
          const cls = 'ws-tray-item' + (isCraving ? ' is-craving' : isFeatured ? ' is-featured' : '');
          const btn = el('button', undefined, cls);
          btn.type = 'button';
          btn.disabled = interactionMode === 'observe';
          const gain = item.category === 'drink' ? `茶水 +${item.hydration}` : `茶点 +${item.satiety}`;
          btn.append(pxIcon(item.item_id, cells, true), el('span', item.name), el('small', gain));
          if (isCraving) {
            btn.append(el('span', '心愿 2×', 'ws-craving-chip'));
          }
          btn.onclick = () => doFeed(item.item_id);
          trayEl.append(btn);
        }
      } else if (name === 'activity') {
        for (const act of ACTIVITIES) {
          const btn = el('button', undefined, 'ws-tray-item');
          btn.type = 'button';
          btn.append(pxIcon(act.icon, cells, true), el('span', act.label));
          btn.onclick = () => doActivity(act.anchor_id, act.pose, act.duration_sec, act.zone_id);
          trayEl.append(btn);
        }
      } else if (name === 'facility') {
        const feat = state.features || {};
        const s = seasonInfo(state).season;
        const gachaRemain = feat.gacha?.free_remaining ?? 2;
        const seasonalLabel = s === 'summer'
          ? (feat.fan_1f_on ? '1F 电扇 · 送风中(点击关闭)' : '1F 电扇 · 打开纳凉')
          : s === 'winter'
            ? (feat.brazier_1f_on !== false ? '1F 红泥暖炉 · 烤火暖手' : '1F 红泥暖炉 · 拨旺炭火')
            : (s === 'spring' ? '1F 桃花瓷瓶 · 闻春香' : '1F 金桂香炉 · 拨香灰');
        const facilities = [
          ['pick_book', `1F 书墙 · 翻《${feat.book?.title || BOOK_TITLES[0]}》`, 'bookshelf', () => openBookshelfModal()],
          ['oven', feat.oven?.ready ? '1F 烤箱 · 取出热乎点心' : feat.oven?.item ? `1F 烤箱 · 烘焙中(${feat.oven.remaining_sec || 0}s)` : '1F 烤箱 · 烘焙点心', 'oven', () => openOvenModal()],
          ['play_music', '1F 唱片机 · 放一首当季旋律', 'gramophone', () => doFacility('play_music')],
          ['gacha', `1F 糖果扭蛋机(今日剩 ${gachaRemain} 次)`, 'gacha', () => openGachaModal()],
          ['seasonal_1f', seasonalLabel, s === 'winter' ? 'fireplace' : SEASON_ICON_CELL[s], () => doFacility('toggle_seasonal_1f')],
          ['lamp_2f', feat.lamp_2f_on !== false ? '2F 床头夜灯 · 开着(点击关灯)' : '2F 床头夜灯 · 关着(点击开灯)', 'lamp', () => doFacility('toggle_lamp_2f')],
          ['mirror_2f', '2F 梳妆镜 · 整理当季发饰', 'mirror', () => doFacility('check_mirror')],
          ['quilt', feat.quilt?.sunning ? '屋顶 · 收下暖棉被' : '屋顶 · 上去晒被子', 'quilt', () => openQuiltModal()],
          ['telescope', '屋顶 · 天文望远镜眺望', 'telescope', () => doFacility('use_telescope')],
          ['rooftop_tea', '屋顶 · 露台四季茶桌喝茶', 'osmanthus_tea', () => doFacility('rooftop_tea')],
          ['wind_vane', '屋顶 · 查看屋顶风向标', 'star', () => doFacility('check_wind_vane')],
          ['pet_cat', `庭院 · 摸摸${feat.cat?.name || '小团子'}`, 'cat_paw', () => doFacility('pet_cat')],
          ['cat_tree', '庭院 · 三层猫爬架', 'cat_paw', () => doFacility('play_cat_tree')],
          ['swing', '庭院 · 花园秋千荡一荡', 'swing', () => doFacility('ride_swing')],
          ['lotus_jar', '庭院 · 青花荷花缸观景', 'osmanthus_tea', () => doFacility('watch_lotus_jar')],
          ['strawberry', `庭院 · 草莓圃(${feat.strawberry?.stage_label || '嫩苗'})`, 'fresh_strawberry', () => openStrawberryModal()],
          ['osmanthus', `庭院 · 摇金桂树(存 ${feat.osmanthus?.stock ?? 0})`, 'osmanthus_tea', () => doFacility('shake_osmanthus')],
          ['windchime', '庭院 · 拨响屋檐风铃', 'music', () => doFacility('ring_windchime')],
          ['yard_tea', '庭院 · 小桌/凉亭喝茶', 'osmanthus_tea', () => doFacility('yard_tea')],
          ['mailbox', `庭院 · 木头信箱(${feat.mailbox_unread ?? state.unread_notes_count ?? 0}封未读)`, 'mailbox', () => openNotesModal()],
        ];
        if (s === 'winter') {
          facilities.push(['snowman', '庭院 · 抱抱红围巾小雪人', 'season_winter', () => doFacility('pat_snowman')]);
        }
        const sprOn = Boolean(backyardInfo(state).sprinkler_active);
        facilities.push(
          ['backyard_crops', '后院 · 查看 24 格农耕地', 'res_food', () => openBackyardPlotModal(1)],
          ['backyard_water', '后院 · 石井打水全部浇灌', 'hydration', () => void runWorldPost('/world/manor/backyard', { action: 'water_all' }, 'water', () => simulateMockBackyard({ action: 'water_all' }))],
          ['backyard_sprinkler', sprOn ? '后院 · 发条洒水器(运转中)' : '后院 · 开启发条洒水器', 'watering_can', () => void runWorldPost('/world/manor/backyard', { action: 'toggle_sprinkler' }, 'water', () => simulateMockBackyard({ action: 'toggle_sprinkler' }))],
          ['backyard_honey', '后院 · 采集三座木蜂箱蜂蜜', 'gacha', () => void runWorldPost('/world/manor/backyard', { action: 'collect_honey' }, 'gacha', () => simulateMockBackyard({ action: 'collect_honey' }))],
          ['backyard_orchard', '后院 · 摇晃四季果树收鲜果', 'osmanthus_tree' in cells ? 'osmanthus_tree' : 'fresh_strawberry', () => void runWorldPost('/world/manor/backyard', { action: 'shake_orchard' }, 'windchime', () => simulateMockBackyard({ action: 'shake_orchard' }))],
          ['backyard_shed', '后院 · 农具木棚补充种子', 'map', () => void runWorldPost('/world/manor/backyard', { action: 'restock_seeds' }, 'note', () => simulateMockBackyard({ action: 'restock_seeds' }))],
          ['basement_ferment', '地下室 · 地窖仓储与橡木发酵坊', 'ferment_barrel', () => openBasementModal()]
        );
        for (const [, title, iconName, handler] of facilities) {
          const btn = el('button', undefined, 'ws-tray-item');
          btn.type = 'button';
          btn.append(pxIcon(iconName, cells, true), el('span', title));
          btn.onclick = handler;
          trayEl.append(btn);
        }
      } else if (name === 'decor') {
        const s = seasonInfo(state).season;
        const gachaCount = state.features?.gacha?.collected_count ?? 0;
        const decors = [
          ['wall_poster_slot', '今日群日报画框', 'star', () => openPosterModal()],
          ['easel_meme_slot', '星糖的梗图画架', 'smug', () => openMemeModal()],
          ['desk_notebook_slot', '星糖的手账本', 'chat', () => openNotebookModal()],
          ['gacha_collection', `糖果扭蛋收藏柜(${gachaCount}/12)`, 'gacha', () => openGachaModal()],
          ['season_modal', '四季风物与季节切换', SEASON_ICON_CELL[s] || 'season_autumn', () => openSeasonModal()],
          ['house_sign', '星糖之家门牌概览', 'map', () => openHouseSignModal()],
        ];
        for (const [, title, iconName, handler] of decors) {
          const btn = el('button', undefined, 'ws-tray-item');
          btn.type = 'button';
          btn.append(pxIcon(iconName, cells, true), el('span', title));
          btn.onclick = handler;
          trayEl.append(btn);
        }
      }
    }

    function isPropVisible(prop) {
      if (prop?.farm_slot_id && Array.isArray(map?.farm_plots) && map.farm_plots.length) {
        return false;
      }
      const season = seasonInfo(state).season;
      if (Array.isArray(prop?.visible_seasons) && prop.visible_seasons.length && !prop.visible_seasons.includes(season)) {
        return false;
      }
      const phase = state.lighting_phase || 'afternoon';
      if (Array.isArray(prop?.visible_phases) && prop.visible_phases.length && !prop.visible_phases.includes(phase)) {
        return false;
      }
      const vw = prop?.visible_when;
      if (!vw) return true;
      const feat = state.features || {};
      if (vw === 'weather_sunny_day') {
        return feat.yard_tea_table_out !== undefined
          ? Boolean(feat.yard_tea_table_out)
          : isSunnyDayCondition(weatherInfo(state).condition, state.lighting_phase, weatherInfo(state).enabled);
      }
      if (vw === 'quilt_sunning') return Boolean(feat.quilt?.sunning);
      if (vw === '!quilt_sunning') return !feat.quilt?.sunning;
      return true;
    }

    function resolveAnimatedFrames(frames, frameWhen, frameFps, nowSec, fallbackRect, windScaled = true) {
      const feat = state.features || {};
      const reduced = prefersReducedMotion();
      if (frameWhen === 'oven_baking') {
        return frames[feat.oven?.item ? 1 : 0] || fallbackRect;
      }
      if (frameWhen === 'lamp_2f_on') {
        return frames[feat.lamp_2f_on !== false ? 1 : 0] || fallbackRect;
      }
      if (frameWhen === 'fan_1f_on') {
        if (!feat.fan_1f_on) return frames[0] || fallbackRect;
        if (reduced) return frames[1] || frames[0];
        return frames[Math.floor(nowSec * 7.5) % frames.length] || fallbackRect;
      }
      if (frameWhen === 'brazier_1f_on') {
        if (feat.brazier_1f_on === false) return frames[0] || fallbackRect;
        if (reduced) return frames[1] || frames[0];
        return frames[Math.floor(nowSec * 2.4) % frames.length] || fallbackRect;
      }
      if (frameWhen === 'gramophone_playing') {
        const playing = (targetPose === 'listening_music' && currentCharZone() === 'room_home_01') || nowSec < musicPlayingUntil;
        if (!playing) return frames[0] || fallbackRect;
        if (reduced) return frames[1] || frames[0];
        return frames[Math.floor(nowSec * 2.5) % frames.length] || fallbackRect;
      }
      if (frameWhen === 'mailbox_unread') {
        const unread = Number(feat.mailbox_unread ?? state.unread_notes_count ?? 0) > 0;
        return unread ? (frames[1] || frames[0]) : (frames[0] || null);
      }
      const swinging = nowSec < ringWindChimeUntil;
      if (reduced && !swinging) return frames[0];
      const windKmh = windScaled ? Number(weatherInfo(state).wind_kmh || 0) : 0;
      const fps = Number(frameFps) > 0
        ? (windScaled ? (windKmh >= 20 ? 7 : windKmh > 0 ? Number(frameFps) : 1.2) : Number(frameFps))
        : (swinging ? 7.5 : 1.4);
      const idx = Math.floor(nowSec * fps) % frames.length;
      return frames[idx] || fallbackRect;
    }

    function resolvePropSrcRect(prop, nowSec) {
      if (prop?.prop_id === 'clockwork_sprinkler' && Array.isArray(prop.active_frames) && prop.active_frames.length && backyardInfo(state).sprinkler_active) {
        return prop.active_frames[Math.floor(nowSec * 4.5) % prop.active_frames.length] || prop.src_rect;
      }
      const feat = state.features || {};
      const season = seasonInfo(state).season;
      const phase = state.lighting_phase || 'afternoon';
      if (prop.ferment_rects) {
        const slots = feat.basement?.ferment_slots || [];
        if (slots.some(b => b.status === 'ready')) return prop.ferment_rects.ready || prop.src_rect;
        if (slots.some(b => b.status === 'fermenting') && Array.isArray(prop.ferment_rects.active_frames) && prop.ferment_rects.active_frames.length) {
          const fIdx = prefersReducedMotion() ? 0 : Math.floor(nowSec * 3) % prop.ferment_rects.active_frames.length;
          return prop.ferment_rects.active_frames[fIdx] || prop.src_rect;
        }
        return prop.ferment_rects.idle || prop.src_rect;
      }
      if (prop.rack_key && Array.isArray(prop.stage_rects) && prop.stage_rects.length) {
        const lvl = Number(feat.basement?.rack_levels?.[prop.rack_key] ?? 0);
        const idx = Math.max(0, Math.min(prop.stage_rects.length - 1, lvl));
        return prop.stage_rects[idx];
      }
      if (prop.season_phase_rects?.[season]?.[phase]) {
        return prop.season_phase_rects[season][phase];
      }
      const windScaled = prop.prop_id === 'wind_vane' || prop.prop_id === 'wind_chime';
      const sFrameSpec = prop.season_frames?.[season];
      if (Array.isArray(sFrameSpec?.frames_rects) && sFrameSpec.frames_rects.length) {
        const picked = resolveAnimatedFrames(sFrameSpec.frames_rects, sFrameSpec.frame_when, sFrameSpec.frame_fps, nowSec, prop.src_rect, windScaled);
        if (picked) return picked;
      }
      if (prop.phase_rects?.[phase]) {
        return prop.phase_rects[phase];
      }
      if (Array.isArray(prop.frames_rects) && prop.frames_rects.length) {
        const picked = resolveAnimatedFrames(prop.frames_rects, prop.frame_when, prop.frame_fps, nowSec, prop.src_rect, windScaled);
        if (picked) return picked;
      }
      if (prop.season_rects?.[season]) {
        return prop.season_rects[season];
      }
      if (Array.isArray(prop.stage_rects) && prop.stage_rects.length) {
        const idx = Math.max(0, Math.min(prop.stage_rects.length - 1, Number(feat.strawberry?.stage || 0)));
        return prop.stage_rects[idx];
      }
      return prop.src_rect;
    }

    async function refreshState() {
      if (isMockMode()) {
        offlineNote = '';
        syncDerivedFeaturesFromWeather();
        renderHud();
        return;
      }
      const group = currentGroupId();
      const query = group ? '?group=' + encodeURIComponent(group) : '';
      const revision = motionRevision;
      try {
        const snap = await api('/world/state' + query);
        if (revision !== motionRevision || journey?.sending || group !== currentGroupId()) return;
        if (journey && (snap.character?.zone_id !== currentCharZone()
            || snap.character?.persona_id !== state.character?.persona_id)) {
          cancelJourney(false);
          showStatus('星糖去了别处，这次互动已取消。');
        }
        state = snap;
        offlineNote = '';
        lastFetchAt = Date.now();
        const transitions = syncServerTransitions(snap);
        if (transitions.newNote) playSfx('note');
        else if (transitions.newTick) playSfx('chime');
        const hasServerOverride = Number(snap?.character?.override_remaining_sec || 0) > 0;
        if (!journey && (!localOverride || Date.now() >= localOverride.until || hasServerOverride)) {
          if (hasServerOverride) localOverride = null;
          applyTargetFromState(snap, !initializedPos);
        }
        renderHud();
      } catch (err) {
        offlineNote = err.status === 404 ? '后端未开启' : '离线预览';
        renderHud();
      }
    }

    function sameTile(first, second) {
      return first?.[0] === second?.[0] && first?.[1] === second?.[1];
    }

    function applyActionSnapshot(snap) {
      // Action responses may omit the weather attached by the full state endpoint.
      state = { ...snap, weather: snap.weather ?? state.weather };
    }

    function cancelJourney(restore = true) {
      if (!journey) return;
      const previous = journey;
      journey = null;
      zoneLoadToken++;
      walkQueue = [];
      previous.leg?.resolve(false);
      if (restore && !previous.sending) applyTargetFromState(state, false);
    }

    function journeyActive(job) {
      return journey === job && interactionMode === 'follow' && job.group === currentGroupId();
    }

    async function portalRoute(start, goal) {
      if (start === goal) return [];
      const maps = Object.fromEntries(await Promise.all(ZONE_ORDER.map(async id => [id, await readZoneMap(id)])));
      const queue = [{ zone: start, route: [] }];
      const visited = new Set([start]);
      while (queue.length) {
        const { zone, route } = queue.shift();
        for (const portal of maps[zone]?.portals || []) {
          const next = portal.target_zone;
          if (!portal.unlocked || !maps[next] || visited.has(next)) continue;
          const via = [...route, { ...portal, from_zone: zone }];
          if (next === goal) return via;
          visited.add(next);
          queue.push({ zone: next, route: via });
        }
      }
      throw new Error('现在没有通往那里的门或楼梯。');
    }

    function waitForArrival(job, zone, tile) {
      if (!journeyActive(job)) return false;
      if (map?.zone_id !== zone || currentCharZone() !== zone || map.collision?.[tile?.[1]]?.[tile?.[0]] !== 0) {
        throw new Error('这个位置现在无法到达。');
      }
      const origin = stepTo || curTile;
      if (!stepTo && sameTile(curTile, tile)) {
        walkQueue = [];
        return true;
      }
      const path = sameTile(origin, tile) ? [] : findPath(map.collision, origin, tile);
      if (!sameTile(origin, tile) && (!path.length || !sameTile(path[path.length - 1], tile))) {
        throw new Error('星糖找不到一条可通行的路。');
      }
      walkQueue = path;
      return new Promise(resolve => { job.leg = { tile, resolve }; });
    }

    async function submitArrival(job, operation, arrival) {
      if (!journeyActive(job)) return null;
      job.sending = true;
      motionRevision++;
      try {
        return await operation(arrival);
      } finally {
        motionRevision++;
        job.sending = false;
      }
    }

    async function guideTo(zone, destination, label, operation) {
      if (interactionMode !== 'follow' || busy || journey?.sending) return null;
      cancelJourney(false);
      const job = { group: currentGroupId(), leg: null, sending: false };
      journey = job;
      audioUnlocked = true;
      manualViewBrowse = false;
      localOverride = null;
      targetAnchor = '';
      targetPose = 'idle_down';
      const start = currentCharZone();
      try {
        showStatus(`星糖正要去${label}…`);
        const route = await portalRoute(start, zone);
        if (!journeyActive(job)) return null;
        if (map?.zone_id !== start || viewZoneId !== start) {
          await ensureZoneAssets(start, { snapToTile: true });
        }
        for (const portal of route) {
          showStatus(`星糖正在跑向${portal.label || '门口'}…`);
          if (!await waitForArrival(job, portal.from_zone, portal.tile)) return null;
          const arrival = { zone_id: portal.from_zone, tile: [...curTile] };
          const result = await submitArrival(job, at => performPortal(portal, at), arrival);
          if (!journeyActive(job)) return null;
          if (!result?.moved) return null;
          if (currentCharZone() !== portal.target_zone || !sameTile(state.character?.tile, portal.target_tile)) {
            throw new Error('星糖的位置发生了变化，请重新选择目标。');
          }
          await ensureZoneAssets(portal.target_zone, { snapToTile: true });
          if (!journeyActive(job)) return null;
        }
        const tile = typeof destination === 'function' ? destination(map) : destination;
        showStatus(`星糖正在跑向${label}…`);
        if (!await waitForArrival(job, zone, tile)) return null;
        const result = await submitArrival(job, operation, { zone_id: zone, tile: [...curTile] });
        if (journeyActive(job) && result?.moved) await ensureZoneAssets(currentCharZone(), { snapToTile: true });
        return result;
      } catch (err) {
        if (journey === job) showStatus(err.message, true);
        return null;
      } finally {
        if (journey === job) {
          journey = null;
          applyTargetFromState(effectiveState(), false);
        }
      }
    }

    function approachAnchor(resolved, label, operation) {
      return guideTo(resolved.zone_id, zoneMap => zoneMap.anchors?.[resolved.anchor_id]?.tile || resolved.tile,
                     label, operation);
    }

    async function doInteract(part) {
      if (interactionMode === 'observe' || busy || journey) return;
      audioUnlocked = true;
      const anchor = currentDrawAnchor();
      const localLines = {
        head: '嘿嘿，被主人摸头啦，发型都要被你揉乱咯。',
        hand: '拉住啦，今天有什么好玩的事要带我一起看吗？',
        trunk: '嗯？戳我干嘛呀，我刚刚可没在偷偷走神哦。',
      };
      const localPose = { head: 'react_shy', hand: 'react_happy', trunk: 'react_smug' };

      if (isMockMode() || state._fallback) {
        localOverride = {
          until: Date.now() + 8000,
          character: { pose: localPose[part] || 'react_happy', thought_bubble: localLines[part], bubble_source: 'override' },
        };
        const nextExp = (state.stats.bond_exp || 0) + 3;
        const nextLvl = 1 + Math.floor(nextExp / 50);
        state.stats.bond_exp = nextExp;
        state.stats.bond_level = nextLvl;
        state.stats.bond_next_exp = nextLvl * 50;
        targetPose = localOverride.character.pose;
        spawnParticles(part === 'trunk' ? 'star' : 'heart', anchor.x, anchor.y);
        playSfx('pat');
        dockStatus.textContent = localLines[part];
        renderHud();
        return;
      }

      const localOnly = !llmCheckbox.checked;
      setBusy(true, localOnly ? '正在回应…' : '正在请星糖认真想一句回复…');
      try {
        const payload = { part, local_only: localOnly, group_id: currentGroupId() };
        if (!localOnly) payload.request_id = makeRequestId();
        const res = await api('/world/interact', 'POST', payload);
        localOverride = null;
        if (res.state) {
          applyActionSnapshot(res.state);
          syncServerTransitions(state);
          applyTargetFromState(state, false);
        }
        const info = res.interaction || {};
        spawnParticles(part === 'trunk' ? 'star' : 'heart', anchor.x, anchor.y);
        playSfx('pat');
        dockStatus.textContent = info.line || '互动完成！';
        renderHud();
      } catch (err) {
        dockStatus.textContent = '互动未能完成：' + err.message;
      } finally {
        setBusy(false);
      }
    }

    function doFeed(itemId) {
      if (interactionMode === 'observe') return null;
      const item = (state.items_catalog || FALLBACK_ITEMS).find(value => value.item_id === itemId);
      if (!item) return null;
      const target = resolveZoneAnchor(item.anchor_id || 'center_rug', 'room_home_01');
      return approachAnchor(target, '茶点旁', arrival => performFeed(itemId, arrival));
    }

    async function performFeed(itemId, arrival) {
      if (busy) return;
      audioUnlocked = true;
      const item = (state.items_catalog || FALLBACK_ITEMS).find(x => x.item_id === itemId);
      if (isMockMode() || state._fallback) {
        if (item) {
          const isCraving = autonomyInfo(state).craving_item === item.item_id;
          state.stats.satiety = Math.min(100, (state.stats.satiety || 80) + (item.satiety || 0));
          state.stats.hydration = Math.min(100, (state.stats.hydration || 80) + (item.hydration || 0));
          const nextExp = (state.stats.bond_exp || 0) + (isCraving ? 16 : 8);
          const nextLvl = 1 + Math.floor(nextExp / 50);
          state.stats.bond_exp = nextExp;
          state.stats.bond_level = nextLvl;
          state.stats.bond_next_exp = nextLvl * 50;
          if (isCraving && state.autonomy?.state) {
            state.autonomy.state.craving_item = '';
            state.autonomy.state.craving_until = 0;
          }
          const resolved = resolveZoneAnchor(item.anchor_id || 'center_rug', '', currentCharZone());
          const tile = (resolved.zone_id === viewZoneId ? map?.anchors?.[resolved.anchor_id]?.tile : null) || resolved.tile;
          manualViewBrowse = false;
          state.character = {
            ...state.character,
            zone_id: resolved.zone_id,
            anchor_id: resolved.anchor_id,
            tile,
            pose: item.pose,
            thought_bubble: isCraving
              ? `诶？这就是我刚才偷偷想着的${item.name}……谢谢主人！`
              : `哇，是${item.name}！谢谢主人的投喂~`,
            bubble_source: 'override',
          };
          localOverride = null;
          applyTargetFromState(state, false);
          spawnParticles('heart', tile[0] * 32 + 16, tile[1] * 32 + 20);
          playSfx('eat');
          dockStatus.textContent = isCraving ? `满足心愿：投喂了 ${item.name}（羁绊双倍）` : `投喂了 ${item.name}`;
          renderHud();
        }
        return;
      }

      setBusy(true, `正在递给星糖 ${item?.name || '茶点'}…`);
      try {
        const res = await api('/world/feed', 'POST', { item_id: itemId, group_id: currentGroupId(), arrival });
        localOverride = null;
        if (res.state) {
          applyActionSnapshot(res.state);
          syncServerTransitions(state);
          applyTargetFromState(state, false);
        }
        if (res.accepted) {
          const anchor = currentDrawAnchor();
          spawnParticles('heart', anchor.x, anchor.y);
          playSfx('eat');
        }
        dockStatus.textContent = res.line || (res.accepted ? '投喂成功！' : '暂时吃不下啦');
        renderHud();
        return res;
      } catch (err) {
        dockStatus.textContent = '投喂失败：' + err.message;
      } finally {
        setBusy(false);
      }
    }

    function doActivity(anchorId, pose, durationSec = 180, explicitZoneId = '') {
      const resolved = resolveZoneAnchor(anchorId, explicitZoneId, viewZoneId);
      const label = ANCHOR_LABEL[anchorId] || '指定角落';
      if (interactionMode === 'observe') {
        showStatus(`正在查看${label}，星糖继续自己的活动。`);
        return null;
      }
      return approachAnchor(resolved, label, arrival => performActivity(resolved, pose, durationSec, arrival));
    }

    async function performActivity(resolved, pose, durationSec, arrival) {
      if (busy) return;
      audioUnlocked = true;
      const anchorId = resolved.anchor_id;
      manualViewBrowse = false;
      if (isMockMode() || state._fallback) {
        const tile = (resolved.zone_id === viewZoneId ? map?.anchors?.[resolved.anchor_id]?.tile : null) || resolved.tile;
        localOverride = null;
        state.character = {
          ...state.character,
          zone_id: resolved.zone_id,
          anchor_id: resolved.anchor_id,
          tile,
          pose,
          thought_bubble: '好呀，我过去待一会儿~',
          bubble_source: 'override',
        };
        applyTargetFromState(state, false);
        dockStatus.textContent = `星糖正在前往${ANCHOR_LABEL[anchorId] || '指定角落'}`;
        renderHud();
        return;
      }

      setBusy(true, '正在切换家园活动…');
      try {
        const payload = {
          anchor_id: resolved.anchor_id,
          pose,
          duration_sec: durationSec,
          group_id: currentGroupId(),
          arrival,
        };
        payload.zone_id = resolved.zone_id;
        const res = await api('/world/activity', 'POST', payload);
        localOverride = null;
        if (res.state) {
          applyActionSnapshot(res.state);
          applyTargetFromState(state, false);
        }
        dockStatus.textContent = `星糖去${ANCHOR_LABEL[anchorId] || '那里'}啦`;
        renderHud();
        return res;
      } catch (err) {
        dockStatus.textContent = '切换活动失败：' + err.message;
      } finally {
        setBusy(false);
      }
    }

    function facilityEffectVisual(action) {
      const nowSec = safeNowSec();
      const anchor = currentDrawAnchor();
      const season = seasonInfo(state).season;
      if (action === 'shake_osmanthus') {
        burstOsmanthusPetals();
        spawnParticles('osmanthus_tea', anchor.x, anchor.y);
      } else if (action === 'ring_windchime') {
        ringWindChimeUntil = nowSec + 3.5;
        spawnParticles('star', 368, 84);
      } else if (action === 'pet_cat' || action === 'play_cat_tree') {
        catNpc.happyUntil = nowSec + 3.5;
        spawnParticles('cat_paw', catNpc.px || anchor.x, catNpc.py || anchor.y);
      } else if (action === 'water_strawberries' || action === 'harvest_strawberries') {
        spawnParticles('fresh_strawberry', anchor.x, anchor.y);
      } else if (action === 'sun_quilt' || action === 'collect_quilt') {
        spawnParticles('quilt', anchor.x, anchor.y);
      } else if (action === 'bake_start' || action === 'bake_collect') {
        spawnParticles('oven', anchor.x, anchor.y);
      } else if (action === 'pick_book') {
        spawnParticles('bookshelf', anchor.x, anchor.y);
      } else if (action === 'yard_tea' || action === 'rooftop_tea') {
        spawnParticles('osmanthus_tea', anchor.x, anchor.y);
      } else if (action === 'play_music') {
        musicPlayingUntil = nowSec + 18;
        spawnParticles('music', anchor.x, anchor.y);
      } else if (action === 'spin_gacha') {
        spawnParticles('gacha', anchor.x, anchor.y);
      } else if (action === 'toggle_seasonal_1f') {
        spawnParticles(season === 'winter' ? 'fireplace' : (SEASON_ICON_CELL[season] || 'steam'), anchor.x, anchor.y);
      } else if (action === 'toggle_lamp_2f') {
        spawnParticles('lamp', anchor.x, anchor.y);
      } else if (action === 'check_mirror') {
        spawnParticles('mirror', anchor.x, anchor.y);
      } else if (action === 'ride_swing') {
        spawnParticles('swing', anchor.x, anchor.y);
      } else if (action === 'watch_lotus_jar') {
        spawnParticles(SEASON_ICON_CELL[season] || 'heart', anchor.x, anchor.y);
      } else if (action === 'pat_snowman') {
        spawnParticles('season_winter', anchor.x, anchor.y);
      } else if (action === 'use_telescope') {
        spawnParticles('telescope', anchor.x, anchor.y);
      } else if (action === 'check_wind_vane') {
        spawnParticles('star', anchor.x, anchor.y);
      }
    }

    function simulateMockFacility(action, item) {
      if (!state.features) state.features = makeFallbackState().features;
      const feat = state.features;
      if (!feat.gacha) feat.gacha = { free_remaining: 2, collected_count: 0, recent_prizes: [] };
      const w = weatherInfo(state);
      const rainy = w.enabled && (w.condition === 'rainy' || w.condition === 'stormy');
      const night = ['night', 'late_night'].includes(state.lighting_phase || 'afternoon');
      const season = seasonInfo(state).season;
      let zoneId = currentCharZone();
      let anchorId = 'center_rug';
      let pose = 'idle_down';
      let line = '好呀~';
      let sfx = 'chime';
      let bond = 4;
      let accepted = true;

      if (action === 'pet_cat') {
        zoneId = 'courtyard_01'; anchorId = 'cat_lawn'; pose = 'petting_cat'; sfx = 'meow';
        feat.cat.affection = (feat.cat.affection || 0) + 1;
        feat.cat.mood = 'happy';
        line = `${feat.cat.name || '小团子'}呼噜呼噜地蹭了蹭我的手心，尾巴都翘起来啦~`;
      } else if (action === 'water_strawberries') {
        zoneId = 'courtyard_01'; anchorId = 'strawberry_patch'; pose = 'watering_plants'; sfx = 'water';
        feat.strawberry.stage = Math.min(2, (feat.strawberry.stage || 0) + 1);
        feat.strawberry.stage_label = ['嫩苗', '开花', '熟透的红草莓'][feat.strawberry.stage];
        line = '给草莓小苗浇过水了，叶片上亮晶晶的~';
      } else if (action === 'harvest_strawberries') {
        zoneId = 'courtyard_01'; anchorId = 'strawberry_patch'; pose = 'watering_plants'; sfx = 'eat';
        if ((feat.strawberry.stage || 0) < 2) {
          accepted = false; bond = 0;
          line = '草莓还在慢慢结果呢，先浇水等它们变红吧~';
        } else {
          feat.strawberry.stage = 0; feat.strawberry.stage_label = '嫩苗';
          feat.strawberry.harvested_total = (feat.strawberry.harvested_total || 0) + 2;
          feat.strawberry.stock = (feat.strawberry.stock || 0) + 2;
          line = '摘到了两颗红扑扑的甜草莓，拿进厨房能烤草莓派了！';
        }
      } else if (action === 'shake_osmanthus') {
        zoneId = 'courtyard_01'; anchorId = 'osmanthus_tree'; pose = 'shaking_tree'; sfx = 'windchime';
        feat.osmanthus.stock = (feat.osmanthus.stock || 0) + 1;
        line = '轻轻晃了晃金桂树枝，落了好多香喷喷的小金花！';
      } else if (action === 'sun_quilt') {
        zoneId = 'rooftop_01'; anchorId = 'quilt_rack'; pose = 'sunning_quilt'; sfx = 'chime';
        if (rainy || night) {
          accepted = false; bond = 0;
          line = rainy ? '外面正下着雨呢，现在晒棉被会淋湿的~' : '天黑以后露水重，等白天出太阳再来晒棉被吧~';
        } else {
          feat.quilt.sunning = true;
          feat.quilt.remaining_sec = 30;
          line = '把星星棉被平铺在屋顶晒架上啦，晒得蓬蓬松松的才好盖。';
        }
      } else if (action === 'collect_quilt') {
        zoneId = 'rooftop_01'; anchorId = 'quilt_rack'; pose = 'sunning_quilt'; sfx = 'chime';
        feat.quilt.sunning = false; feat.quilt.fresh = true; feat.quilt.remaining_sec = 0;
        line = '棉被晒出暖融融的太阳味啦，抱回二楼小床盖上一定很舒服！';
      } else if (action === 'bake_start') {
        zoneId = 'room_home_01'; anchorId = 'kitchen_oven'; pose = 'baking'; sfx = 'oven';
        const bakeItem = item === 'strawberry_pie' ? 'strawberry_pie' : 'star_cookie';
        feat.oven.item = bakeItem; feat.oven.ready = true; feat.oven.remaining_sec = 0;
        line = `把${bakeItem === 'strawberry_pie' ? '草莓派' : '星星黄油曲奇'}送进烤箱啦，香味很快就要飘出来咯~`;
      } else if (action === 'bake_collect') {
        zoneId = 'room_home_01'; anchorId = 'kitchen_oven'; pose = 'eating_snack'; sfx = 'eat';
        const baked = feat.oven.item || 'star_cookie';
        feat.oven.item = ''; feat.oven.ready = false; feat.oven.remaining_sec = 0;
        line = `叮！现烤的${baked === 'strawberry_pie' ? '草莓派' : '星星黄油曲奇'}出炉啦，主人趁热尝尝？`;
      } else if (action === 'pick_book') {
        zoneId = 'room_home_01'; anchorId = 'bookshelf'; pose = 'browsing_books'; sfx = 'note';
        const curIdx = BOOK_TITLES.indexOf(feat.book.title);
        const totalPages = Math.max(1, Number(feat.book.total_pages || 120));
        const curPage = Math.max(0, Number(feat.book.page || 0));
        if (!item || item === 'next' || item === feat.book.title) {
          if (curPage + 15 >= totalPages && (!item || item === 'next')) {
            feat.book.title = BOOK_TITLES[(Math.max(0, curIdx) + 1) % BOOK_TITLES.length];
            feat.book.page = 15;
          } else {
            feat.book.page = (curPage + 15) >= totalPages ? 0 : curPage + 15;
          }
        } else if (BOOK_TITLES.includes(item)) {
          feat.book.title = item;
          feat.book.page = 15;
        }
        line = `从整面墙的书架抽了《${feat.book.title}》，今天翻到第 ${feat.book.page} 页啦。`;
      } else if (action === 'ring_windchime') {
        zoneId = 'courtyard_01'; anchorId = 'wind_chime'; pose = 'ringing_chime'; sfx = 'windchime';
        line = '屋檐下的玻璃小风铃叮铃铃响起来，风好像一下子变温柔了。';
      } else if (action === 'yard_tea') {
        const sunOut = Boolean(feat.yard_tea_table_out);
        zoneId = 'courtyard_01'; anchorId = sunOut ? 'yard_tea_table' : 'gazebo'; pose = 'gazebo_tea'; sfx = 'eat';
        accepted = true;
        line = sunOut
          ? '晴天把小茶桌搬出来啦，晒着太阳喝茶我就满足啦！'
          : '今天院子里的茶桌收起来啦，去小凉亭喝茶也能听风看雨~';
      } else if (action === 'play_cat_tree') {
        zoneId = 'courtyard_01'; anchorId = 'cat_tree'; pose = 'petting_cat'; sfx = 'meow'; bond = 2;
        feat.cat.affection = (feat.cat.affection || 0) + 1;
        feat.cat.mood = 'happy';
        line = `${feat.cat.name || '小团子'}从三层猫爬架上探出脑袋，伸爪和我碰了碰~`;
      } else if (action === 'play_music') {
        zoneId = 'room_home_01'; anchorId = 'gramophone'; pose = 'listening_music'; sfx = 'music'; bond = 0;
        line = {
          spring: '放一张像春风一样轻的唱片，桃花味的旋律慢慢转~',
          summer: '竹帘外的蝉声配一张清清凉凉的唱片，午后也没那么热啦~',
          autumn: '唱片里飘出金桂和红枫的味道，秋天就该慢慢听~',
          winter: '把唱片机调得暖暖的，红泥暖炉边听歌最舒服~',
        }[season];
      } else if (action === 'spin_gacha') {
        zoneId = 'room_home_01'; anchorId = 'gacha_machine'; pose = 'react_happy'; sfx = 'gacha';
        if ((feat.gacha.free_remaining ?? 0) <= 0) {
          accepted = false; bond = 0;
          line = '今天的硬币用完啦，明天再来扭~';
        } else {
          feat.gacha.free_remaining -= 1;
          const prize = GACHA_PRIZES_FALLBACK[Math.floor(Math.random() * GACHA_PRIZES_FALLBACK.length)];
          const recent = Array.isArray(feat.gacha.recent_prizes) ? [...feat.gacha.recent_prizes] : [];
          if (!recent.includes(prize)) feat.gacha.collected_count = (feat.gacha.collected_count || 0) + 1;
          recent.push(prize);
          feat.gacha.recent_prizes = recent.slice(-5);
          bond = 5;
          line = `硬币转了一圈，掉出一枚「${prize}」，收藏里又多了一件小宝贝~`;
        }
      } else if (action === 'toggle_seasonal_1f') {
        zoneId = 'room_home_01'; anchorId = 'seasonal_comfort_1f'; bond = 0;
        if (season === 'summer') {
          feat.fan_1f_on = !feat.fan_1f_on;
          pose = feat.fan_1f_on ? 'sitting_rest' : 'idle_stretch'; sfx = 'switch';
          line = feat.fan_1f_on ? '打开竹帘边的小电扇，凉风转起来，整个人都松快啦~' : '关掉小电扇，让屋子安静一会儿~';
        } else if (season === 'winter') {
          feat.brazier_1f_on = feat.brazier_1f_on === false;
          pose = 'warming_hands'; sfx = 'switch';
          line = feat.brazier_1f_on ? '把红泥暖炉拨得更旺一点，顺手温一杯热红茶~' : '把暖炉调小一点，屋里留着一点温温的暖气~';
        } else {
          pose = 'sitting_rest'; sfx = 'chime';
          line = season === 'spring' ? '凑近花瓶闻了闻樱桃花，春天的香气轻轻落在肩头~' : '拨了拨金桂香炉里的香灰，秋天的甜香慢慢散开~';
        }
      } else if (action === 'toggle_lamp_2f') {
        zoneId = 'room_2f_01'; anchorId = 'bedside_lamp'; pose = 'idle_left'; sfx = 'switch'; bond = 0;
        feat.lamp_2f_on = feat.lamp_2f_on === false;
        line = feat.lamp_2f_on ? '打开床头暖光夜灯，二楼一下子变得软乎乎的~' : '关掉床头灯，留一点窗外的星光就够啦~';
      } else if (action === 'check_mirror') {
        zoneId = 'room_2f_01'; anchorId = 'vanity_mirror'; pose = 'primp_mirror'; sfx = 'chime'; bond = 2;
        line = {
          spring: '对着镜子别好小桃花发卡，碎发也乖乖听话啦~',
          summer: '把碎发别到耳后，编织发饰清清爽爽，夏风都变凉啦~',
          autumn: '理了理衣领，金桂色的发绳很衬今天的光线~',
          winter: '把毛线帽和红围巾理理好，二楼暖光里的自己精神满满~',
        }[season];
      } else if (action === 'ride_swing') {
        zoneId = 'courtyard_01'; anchorId = 'garden_swing'; pose = 'swinging'; sfx = 'windchime'; bond = 0;
        line = '坐在秋千上轻轻晃呀晃，风从耳边吹过去真舒服~';
      } else if (action === 'watch_lotus_jar') {
        zoneId = 'courtyard_01'; anchorId = 'lotus_jar'; pose = 'idle_up'; sfx = 'water'; bond = 0;
        line = {
          spring: '青花缸里冒出几枝嫩嫩的荷尖，春天真的来啦~',
          summer: '满缸荷花开得正好，风一吹，水面都是粉白色的影子~',
          autumn: '荷梗慢慢枯了，听风穿过残叶，也有另一种安静的美~',
          winter: '缸面结了一层薄冰，底下的荷根正悄悄等着春天~',
        }[season];
      } else if (action === 'pat_snowman') {
        zoneId = 'courtyard_01'; anchorId = 'winter_snowman'; pose = 'warming_hands'; sfx = 'pat';
        if (season !== 'winter') {
          accepted = false; bond = 0;
          line = '雪人只有在冬天才会堆起来哦';
        } else {
          bond = 3;
          line = '伸手替小雪人把红围巾理正，它好像也笑得更开心啦~';
        }
      } else if (action === 'use_telescope') {
        zoneId = 'rooftop_01'; anchorId = 'telescope'; pose = 'peeking_telescope'; sfx = 'chime'; bond = 0;
        if (rainy) {
          accepted = false;
          line = '下雨啦，先把望远镜收好，等天晴再去看星星~';
        } else {
          line = night ? '顺着望远镜往夜空看，二十八宿像撒开的碎钻~' : '白天从望远镜里看远处的山和屋瓦，云慢慢飘过去，心也静下来啦~';
        }
      } else if (action === 'rooftop_tea') {
        zoneId = 'rooftop_01'; anchorId = 'rooftop_tea_stand'; pose = 'drinking_tea'; sfx = 'eat'; bond = 0;
        line = {
          spring: '露台茶桌上摆着青团和清茶，春风把茶香吹得软软的~',
          summer: '倒一杯冰梅汤，配着竹帘外的风，暑气一下退远啦~',
          autumn: '剥一颗糖栗，配热茶看红枫，秋天的午后刚刚好~',
          winter: '捧着姜枣茶坐在露台，热气把围巾都熏得暖暖的~',
        }[season];
      } else if (action === 'check_wind_vane') {
        zoneId = 'rooftop_01'; anchorId = 'wind_vane'; pose = 'idle_right'; sfx = 'windchime'; bond = 0;
        line = '风向标慢慢指着风来的方向，轻轻的风正适合发呆~';
      }

      if (bond > 0) {
        const nextExp = (state.stats.bond_exp || 0) + bond;
        const nextLvl = 1 + Math.floor(nextExp / 50);
        state.stats.bond_exp = nextExp;
        state.stats.bond_level = nextLvl;
        state.stats.bond_next_exp = nextLvl * 50;
      }
      const targetTile = resolveZoneAnchor(anchorId, zoneId).tile;
      state.character = {
        ...state.character,
        zone_id: zoneId,
        anchor_id: anchorId,
        tile: targetTile,
        pose,
        thought_bubble: line,
        bubble_source: 'override',
      };
      return { ok: true, accepted, action, line, bond_gained: bond, sfx, state };
    }

    function doFacility(action, item = '') {
      const teaAnchor = state.features?.yard_tea_table_out ? 'yard_tea_table' : 'gazebo';
      const [zone, anchorId] = action === 'yard_tea'
        ? ['courtyard_01', teaAnchor]
        : FACILITY_ANCHORS[action] || [];
      const target = state.facility_targets?.[action] || resolveZoneAnchor(anchorId, zone);
      const label = ANCHOR_LABEL[target.anchor_id] || (action === 'pet_cat' ? '小团子旁边' : '设施旁');
      if (interactionMode === 'observe') {
        const cat = state.features?.cat;
        const detail = action === 'pet_cat' ? `${cat?.name || '小团子'} · 亲密度 ${cat?.affection ?? 0}`
          : action === 'shake_osmanthus' ? `桂花余量 ${state.features?.osmanthus?.stock ?? 0}` : label;
        showStatus(`正在查看${detail}，星糖继续自己的活动。`);
        return null;
      }
      if (!anchorId) return null;
      return approachAnchor(target, label, arrival => performFacility(action, item, arrival));
    }

    async function performFacility(action, item, arrival) {
      if (busy) return null;
      audioUnlocked = true;
      manualViewBrowse = false;
      if (isMockMode() || state._fallback) {
        const res = simulateMockFacility(action, item);
        localOverride = null;
        applyTargetFromState(state, false);
        if (res.accepted !== false) {
          playSfx(res.sfx || 'chime');
          facilityEffectVisual(action);
        }
        showStatus(res.line, !res.accepted, !res.accepted);
        renderHud();
        return res;
      }

      setBusy(true, '正在与家园设施互动…');
      try {
        const res = await api('/world/facility', 'POST', {
          action,
          item: item || '',
          group_id: currentGroupId(),
          arrival,
        });
        localOverride = null;
        if (res.state) {
          applyActionSnapshot(res.state);
          syncServerTransitions(state);
          applyTargetFromState(state, false);
        }
        if (res.accepted !== false) {
          playSfx(res.sfx || 'chime');
          facilityEffectVisual(action);
        }
        showStatus(res.line || '互动完成！', res.accepted === false, res.accepted === false);
        renderHud();
        return res;
      } catch (err) {
        showStatus('互动未能完成：' + err.message, true);
        if (err.code === 'arrival_mismatch') void refreshState();
        return null;
      } finally {
        setBusy(false);
      }
    }

    function doPortal(portalId) {
      const fromZone = viewZoneId;
      const portal = map?.portals?.find(p => p.portal_id === portalId)
        || state?.zones?.[fromZone]?.portals?.find(p => p.portal_id === portalId);
      if (!portal?.unlocked) {
        showStatus(portal?.unlock_hint || '该区域暂未开放。');
        return null;
      }
      if (interactionMode === 'observe') return browseZone(portal.target_zone);
      return guideTo(fromZone, portal.tile, portal.label || '门口',
                     arrival => performPortal({ ...portal, from_zone: fromZone }, arrival));
    }

    async function performPortal(portal, arrival) {
      const portalId = portal.portal_id;
      const fromZone = portal.from_zone;
      const isStair = portalId.includes('2f') || portalId.includes('1f') || portalId.includes('rooftop');
      const sfxName = isStair ? 'stairs' : 'door';
      manualViewBrowse = false;

      if (isMockMode() || state._fallback) {
        const tZone = portal.target_zone || 'room_home_01';
        const tTile = portal.target_tile || ZONE_META[tZone]?.default_tile || [8, 6];
        playSfx(sfxName);
        localOverride = null;
        state.character = {
          ...state.character,
          zone_id: tZone,
          anchor_id: 'door_mat',
          tile: tTile,
          pose: 'idle_down',
          thought_bubble: `来到${ZONE_META[tZone]?.label || '新区域'}啦~`,
          bubble_source: 'override',
        };
        applyTargetFromState(state, true);
        showStatus(`已切换至 ${ZONE_META[tZone]?.label || tZone}`, false, true);
        renderHud();
        return { moved: true, state };
      }

      setBusy(true, '正在切换区域…');
      try {
        const res = await api('/world/portal', 'POST', {
          portal_id: portalId,
          from_zone: fromZone,
          group_id: currentGroupId(),
          arrival,
        });
        if (res.moved && res.state) {
          playSfx(sfxName);
          localOverride = null;
          applyActionSnapshot(res.state);
          syncServerTransitions(state);
          applyTargetFromState(state, true);
          showStatus(`已来到 ${ZONE_META[currentCharZone()]?.label || '新区域'}！`, false, true);
          renderHud();
        } else {
          const doorTile = map?.anchors?.door_mat?.tile || [8, 10];
          const msg = res.message || portal?.unlock_hint || '该区域暂未开放';
          localOverride = {
            until: Date.now() + 8000,
            character: { anchor_id: 'door_mat', tile: doorTile, pose: 'react_confused', thought_bubble: msg, bubble_source: 'local' },
          };
          targetPose = 'react_confused';
          targetAnchor = 'door_mat';
          showStatus(msg, true);
          renderHud();
        }
        return res;
      } catch (err) {
        showStatus(err.message, true);
      } finally {
        setBusy(false);
      }
    }

    function walkLocallyTo(tile, endPose, bubble) {
      if (!map?.collision) return;
      const origin = stepTo || curTile;
      const path = findPath(map.collision, origin, tile);
      if (path.length) walkQueue = path;
      else if (!stepTo) curTile = tile;
      targetPose = endPose || 'idle_down';
      targetAnchor = 'local';
      localOverride = {
        until: Date.now() + 10000,
        character: { tile, pose: targetPose, thought_bubble: bubble || state.character?.thought_bubble || '', bubble_source: 'local' },
      };
      renderHud();
    }

    /* 画布点击命中检测 */
    function canvasPoint(event) {
      const rect = canvas.getBoundingClientRect();
      if (!rect.width || !rect.height) return null;
      const { w, h } = canvasDims();
      return {
        x: ((event.clientX - rect.left) / rect.width) * w,
        y: ((event.clientY - rect.top) / rect.height) * h,
      };
    }

    function hitTarget(pt) {
      if (!pt || !map) return null;
      const T = map.tile_size || 32;
      if (viewZoneId === currentCharZone()) {
        const ch = currentDrawAnchor();
        const left = ch.x - 24;
        const top = ch.y - 42;
        if (pt.x >= left && pt.x <= left + 48 && pt.y >= top && pt.y <= top + 48) {
          const relY = (pt.y - top) / 48;
          const part = relY < 0.45 ? 'head' : (relY < 0.72 ? 'hand' : 'trunk');
          return { kind: 'character', part, label: part === 'head' ? '摸摸星糖的头' : part === 'hand' ? '牵牵星糖的手' : '戳戳星糖', x: ch.x, y: top };
        }
      }
      const noteBadge = unreadNoteTarget();
      if (noteBadge && pt.x >= noteBadge.x - 2 && pt.x <= noteBadge.x + 26 && pt.y >= noteBadge.y - 4 && pt.y <= noteBadge.y + 26) {
        return {
          kind: 'note_badge',
          badge: noteBadge,
          label: `查看未读小纸条（${noteBadge.unreadCount}）`,
          x: noteBadge.x + 12,
          y: noteBadge.y - 4,
        };
      }
      if (viewZoneId === 'courtyard_01' && map.npcs?.cat) {
        const [fw, fh] = map.npcs.cat.frame_size || [32, 32];
        const [ax, ay] = map.npcs.cat.anchor_px || [16, 26];
        const cx = catNpc.px - ax;
        const cy = catNpc.py - ay;
        if (pt.x >= cx && pt.x <= cx + fw && pt.y >= cy && pt.y <= cy + fh) {
          return { kind: 'cat', label: `摸摸${state.features?.cat?.name || '小团子'}`, x: catNpc.px, y: cy };
        }
      }
      for (const portal of map.portals || []) {
        const [rx, ry, rw, rh] = portalHitBox(portal, T);
        if (pt.x >= rx && pt.x <= rx + rw && pt.y >= ry && pt.y <= ry + rh) {
          return { kind: 'portal', portal, label: portal.label || '推门看看', x: rx + rw / 2, y: ry };
        }
      }
      if (viewZoneId === 'backyard_01' && Array.isArray(map.farm_plots)) {
        const plotsState = backyardInfo().plots || [];
        for (const fp of map.farm_plots) {
          const [dx, dy, pw, ph] = fp.dest_px;
          if (pt.x >= dx && pt.x <= dx + pw && pt.y >= dy && pt.y <= dy + ph) {
            const ps = plotsState.find(s => s.slot_id === fp.slot_id) || {};
            const stText = !ps.unlocked ? '未开垦田垄(点击开荒)' : ps.crop_id ? `${ps.crop_name} · ${ps.stage_label}` : '已开垦空地(点击播种)';
            return { kind: 'farm_plot', slotId: fp.slot_id, label: `后院第${fp.slot_id}块：${stText}`, x: dx + pw / 2, y: dy };
          }
        }
      }
      const propsOrdered = (map.props || []).filter(isPropVisible)
        .sort((a, b) => (a.overlay ? 1 : 0) - (b.overlay ? 1 : 0))
        .reverse();
      const nowSec = safeNowSec();
      for (const prop of propsOrdered) {
        if (!prop.clickable || prop.portal_id) continue;
        const [dx, dy] = prop.dest_px;
        const [, , w, h] = resolvePropSrcRect(prop, nowSec);
        if (pt.x >= dx && pt.x <= dx + w && pt.y >= dy && pt.y <= dy + h) {
          return { kind: 'prop', prop, label: prop.label, x: dx + w / 2, y: dy };
        }
      }
      const tx = Math.floor(pt.x / T);
      const ty = Math.floor(pt.y / T);
      if (map.collision?.[ty]?.[tx] === 0) {
        return { kind: 'floor', tile: [tx, ty] };
      }
      return null;
    }

    function onCanvasMove(event) {
      const target = hitTarget(canvasPoint(event));
      if (!target || target.kind === 'floor') {
        hoveredTarget = null;
        hoverEl.hidden = true;
        canvas.style.cursor = target ? 'pointer' : 'default';
        return;
      }
      const { w, h } = canvasDims();
      hoveredTarget = target;
      canvas.style.cursor = 'pointer';
      const observeLabel = target.kind === 'portal' ? `看看${ZONE_META[target.portal.target_zone]?.short || '另一边'}`
        : target.kind === 'cat' ? `查看${state.features?.cat?.name || '小团子'}`
        : target.kind === 'character' ? '看看星糖在做什么' : target.label;
      hoverEl.textContent = interactionMode === 'observe' ? observeLabel : target.label;
      hoverEl.style.left = Math.max(12, Math.min(88, (target.x / w) * 100)) + '%';
      hoverEl.style.top = Math.max(10, Math.min(90, (target.y / h) * 100)) + '%';
      hoverEl.hidden = false;
    }

    function onCanvasClick(event) {
      if (suppressNextCanvasClick) {
        suppressNextCanvasClick = false;
        return;
      }
      audioUnlocked = true;
      handleStageTarget(hitTarget(canvasPoint(event)));
    }

    function handleStageTarget(target) {
      if (!target) return;
      if (target.kind === 'character') {
        if (interactionMode === 'observe') openBubbleDialog();
        else doInteract(target.part);
      } else if (target.kind === 'note_badge') {
        openNotesModal();
      } else if (target.kind === 'cat') {
        void doFacility('pet_cat');
      } else if (target.kind === 'farm_plot') {
        openBackyardPlotModal(target.slotId);
      } else if (target.kind === 'portal') {
        void doPortal(target.portal.portal_id);
      } else if (target.kind === 'prop') {
        const p = target.prop;
        const id = p.prop_id;
        const backyardActionMap = {
          farm_well: ['water_all', 'water', 'hydration', 144, 112],
          orchard_tree_1: ['shake_orchard', 'windchime', 'petals', 72, 290],
          orchard_tree_2: ['shake_orchard', 'windchime', 'petals', 168, 286],
          beehive_1: ['collect_honey', 'gacha', 'star', 492, 108],
          beehive_2: ['collect_honey', 'gacha', 'star', 528, 110],
          beehive_3: ['collect_honey', 'gacha', 'star', 564, 104],
          clockwork_sprinkler: ['toggle_sprinkler', 'water', 'hydration', 400, 326],
          tool_shed: ['restock_seeds', 'note', 'star', 290, 68],
          compost_bin: ['compost_boost', 'water', 'hydration', 507, 352],
        };
        if (p.portal_id) {
          void doPortal(p.portal_id);
        } else if (id === 'bed') {
          void doActivity('bed', 'sleeping', 180, 'room_2f_01');
        } else if (id === 'skylight' || id === 'skylight_window') {
          void doActivity('skylight', 'stargazing', 180, 'room_2f_01');
        } else if (id === 'attic_corner') {
          void doActivity('attic_corner', 'sitting_rest', 120, 'room_2f_01');
        } else if (id === 'rooftop_bench') {
          void doActivity('rooftop_bench', 'sitting_rest', 120, 'rooftop_01');
        } else if (id === 'window_nook') {
          const next = targetPose === 'reading' ? 'listening_music' : 'reading';
          void doActivity('window_nook', next, 180, 'room_home_01');
        } else if (id === 'tea_bar') {
          if (activeTray !== 'feed') toggleTray('feed');
          else void doActivity('tea_bar', 'drinking_tea', 120, 'room_home_01');
        } else if (id === 'bookshelf') {
          openBookshelfModal();
        } else if (id === 'kitchen_oven') {
          openOvenModal();
        } else if (id === 'quilt_rack_empty' || id === 'quilt_rack_full') {
          openQuiltModal();
        } else if (id === 'strawberry_patch') {
          openStrawberryModal();
        } else if (id === 'house_sign') {
          openHouseSignModal();
        } else if (id === 'wind_chime') {
          void doFacility('ring_windchime');
        } else if (id === 'osmanthus_tree') {
          void doFacility('shake_osmanthus');
        } else if (id === 'gazebo') {
          void doActivity('gazebo', 'gazebo_tea', 180, 'courtyard_01');
        } else if (id === 'yard_tea_table') {
          void doFacility('yard_tea');
        } else if (id === 'computer_desk') {
          openNotebookModal();
        } else if (id === 'art_easel') {
          openMemeModal();
        } else if (id === 'wall_poster_slot') {
          openPosterModal();
        } else if (id === 'mailbox') {
          openNotesModal();
        } else if (id === 'garden_swing') {
          void doFacility('ride_swing');
        } else if (id === 'cat_tree') {
          void doFacility('play_cat_tree');
        } else if (id === 'lotus_jar') {
          void doFacility('watch_lotus_jar');
        } else if (id === 'winter_snowman') {
          void doFacility('pat_snowman');
        } else if (id === 'gramophone') {
          void doFacility('play_music');
        } else if (id === 'cozy_sofa') {
          void doActivity('cozy_sofa', 'sitting_rest', 150, 'room_home_01');
        } else if (id === 'seasonal_comfort_1f') {
          void doFacility('toggle_seasonal_1f');
        } else if (id === 'gacha_machine') {
          openGachaModal();
        } else if (id === 'cat_cushion_1f') {
          playSfx('meow');
          showStatus(`${state.features?.cat?.name || '小团子'}的软棉坐垫晒得蓬松松的，窝着真舒服~`, false, true);
        } else if (id === 'plant_1f_left' || id === 'plant_1f_right') {
          playSfx('chime');
          const s = seasonInfo(state).season;
          showStatus(s === 'winter' ? '窗边金桔盆栽挂满了亮澄澄的小果子，屋里添了好多喜气~' : '角落的琴叶榕擦得干干净净，绿油油的真好看~', false, true);
        } else if (id === 'south_garden_gate' || id === 'south_gate') {
          playSfx('windchime');
          showStatus('推开暖木藤蔓院门看一眼外面：小雏菊随风轻晃，今天也是安宁悠闲的一天~', false, true);
        } else if (id === 'bedside_lamp') {
          void doFacility('toggle_lamp_2f');
        } else if (id === 'vanity_mirror') {
          void doFacility('check_mirror');
        } else if (id === 'plush_beanbag') {
          void doActivity('plush_beanbag', 'sitting_rest', 150, 'room_2f_01');
        } else if (id === 'telescope') {
          void doFacility('use_telescope');
        } else if (id === 'rooftop_tea_stand') {
          void doFacility('rooftop_tea');
        } else if (id === 'wind_vane') {
          void doFacility('check_wind_vane');
        } else if (id === 'crop_rack' || id === 'material_rack' || id === 'pastry_rack' || id === 'cheese_rack' || id === 'ferment_barrels' || id === 'ledger') {
          openBasementModal();
        } else if (backyardActionMap[id]) {
          if (interactionMode === 'observe') {
            openBackyardPlotModal(1);
            return;
          }
          const [bAct, bSfx, pKind, fxX, fxY] = backyardActionMap[id];
          void runWorldPost('/world/manor/backyard', { action: bAct }, bSfx, () => simulateMockBackyard({ action: bAct })).then(r => {
            if (!r) return;
            if (pKind === 'petals') burstOsmanthusPetals();
            else spawnParticles(pKind, fxX, fxY);
            addFloatingPopup(fxX, fxY - 12, r.accepted === false ? '冷却中' : (p.label || '完成'), r.accepted === false ? '#ffd699' : '#fff3b0');
          });
        }
      } else if (target.kind === 'floor') {
        if (interactionMode === 'observe') return;
        if (viewZoneId !== currentCharZone()) {
          void doActivity('center_rug', 'idle_down', 120, viewZoneId);
        } else {
          void guideTo(viewZoneId, target.tile, '这里', () => {
            walkLocallyTo(target.tile, 'idle_down', '在这里转转看看~');
            return null;
          });
        }
      }
    }

    /* 弹窗辅助与设施专属小窗 */
    function openModal(title, buildBody) {
      const dlg = el('dialog', undefined, 'ws-dialog');
      const titleId = 'ws-dlg-title-' + Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
      if ('closedBy' in dlg) dlg.setAttribute('closedby', 'any');
      dlg.setAttribute('aria-labelledby', titleId);
      const head = el('div', undefined, 'ws-dialog-head');
      const heading = el('h3', title);
      heading.id = titleId;
      const close = el('button', '关闭', 'ws-pill-btn');
      close.type = 'button';
      close.onclick = () => dlg.close();
      head.append(heading, close);
      const body = el('div', undefined, 'ws-dialog-body');
      dlg.append(head, body);
      if (!('closedBy' in dlg)) {
        let downOutside = false;
        const isOutside = e => {
          if (typeof dlg.getBoundingClientRect !== 'function') return e.target === dlg;
          const r = dlg.getBoundingClientRect();
          if (!r || !r.width || !r.height) return e.target === dlg;
          return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
        };
        dlg.addEventListener('pointerdown', e => { downOutside = isOutside(e); });
        dlg.addEventListener('pointerup', e => { if (downOutside && isOutside(e)) dlg.close(); });
      }
      dlg.addEventListener('close', () => dlg.remove(), { once: true });
      document.body.append(dlg);
      dlg.showModal();
      void buildBody(body, dlg);
    }

    function chooseFacility(dialog, action, item = '') {
      if (interactionMode === 'observe' || busy || journey?.sending) return;
      dialog.close();
      void doFacility(action, item);
    }

    function openBookshelfModal() {
      openModal('原木整墙书架', (body, dlg) => {
        const renderContent = (msg = '') => {
          const book = state.features?.book || { title: BOOK_TITLES[0], page: 0, total_pages: 120 };
          body.replaceChildren();
          const card = el('div', undefined, 'ws-dialog-card');
          card.append(
            el('strong', `当前在读：《${book.title}》`),
            el('p', `阅读进度：第 ${book.page || 0} / ${book.total_pages || 120} 页`)
          );
          const acts = el('div', undefined, 'ws-dialog-actions');
          const nextBtn = el('button', '抽本/翻看下一页', 'ws-dock-btn');
          nextBtn.type = 'button';
          nextBtn.onclick = () => chooseFacility(dlg, 'pick_book');
          acts.append(nextBtn);
          for (const title of BOOK_TITLES) {
            const b = el('button', title, 'ws-city-chip' + (book.title === title ? ' is-active' : ''));
            b.type = 'button';
            b.onclick = () => chooseFacility(dlg, 'pick_book', title);
            acts.append(b);
          }
          acts.hidden = interactionMode === 'observe';
          body.append(card, acts);
          if (msg) body.append(el('p', msg, 'ws-feedback-line'));
        };
        renderContent();
      });
    }

    function openOvenModal() {
      openModal('小厨房与点心烤箱', (body, dlg) => {
        const renderContent = (msg = '') => {
          const oven = state.features?.oven || {};
          const stock = state.features?.strawberry?.stock ?? 0;
          body.replaceChildren();
          const card = el('div', undefined, 'ws-dialog-card');
          if (!oven.item) {
            card.append(
              el('strong', '烤箱空闲中'),
              el('p', `当前草莓篮存货：${stock} 颗。可以烤香喷喷的草莓派或星星黄油曲奇~`)
            );
          } else if (oven.ready) {
            card.append(el('strong', '点心已烤好出炉！'), el('p', `快把热乎的${oven.item === 'strawberry_pie' ? '现烤草莓派' : '星星黄油曲奇'}拿出来吧~`));
          } else {
            card.append(el('strong', '正在暖烘烘地烘焙…'), el('p', `距离出炉还有约 ${oven.remaining_sec || 0} 秒。`));
          }
          const acts = el('div', undefined, 'ws-dialog-actions');
          if (oven.item && oven.ready) {
            const takeBtn = el('button', '取出刚烤好的点心', 'ws-dock-btn');
            takeBtn.type = 'button';
            takeBtn.onclick = () => chooseFacility(dlg, 'bake_collect');
            acts.append(takeBtn);
          } else if (!oven.item) {
            const pieBtn = el('button', '烤现烤草莓派', 'ws-dock-btn');
            pieBtn.type = 'button';
            pieBtn.onclick = () => chooseFacility(dlg, 'bake_start', 'strawberry_pie');
            const cookieBtn = el('button', '烤星星黄油曲奇', 'ws-dock-btn');
            cookieBtn.type = 'button';
            cookieBtn.onclick = () => chooseFacility(dlg, 'bake_start', 'star_cookie');
            acts.append(pieBtn, cookieBtn);
          }
          acts.hidden = interactionMode === 'observe';
          body.append(card, acts);

          // 地下室原料多配方批量点心工坊
          const bm = basementInfo(state);
          const inv = bm.inventory || {};
          const craftCard = el('div', undefined, 'ws-dialog-card');
          craftCard.append(el('strong', '地下室食材 · 六大名点批量工坊'));
          craftCard.append(el('p', `地窖存货：鲜草莓 ${inv.raw_strawberry ?? 0} · 金麦穗 ${inv.raw_wheat ?? 0} · 蜂蜜 ${inv.raw_honey ?? 0} · 面粉 ${inv.flour_bag ?? 0} · 芝士 ${inv.alpine_cheese ?? 0} · 干桂花 ${inv.raw_osmanthus ?? 0}`));
          const craftActs = el('div', undefined, 'ws-dialog-actions');
          for (const rec of bm.pastry_recipes || []) {
            const cBtn = el('button', `批量烘焙：${rec.name}`, 'ws-city-chip');
            cBtn.type = 'button';
            cBtn.onclick = async () => {
              try {
                const res = await runWorldPost('/world/manor/backyard', { action: 'craft_pastry', recipe_id: rec.recipe_id, count: 1 }, 'oven', () => simulateMockBackyard({ action: 'craft_pastry', recipe_id: rec.recipe_id, count: 1 }));
                renderContent(res.line || `做完啦~`);
              } catch (err) {
                renderContent(err.message);
              }
            };
            craftActs.append(cBtn);
          }
          craftCard.append(craftActs);
          body.append(craftCard);
          if (msg) body.append(el('p', msg, 'ws-feedback-line'));
        };
        renderContent();
      });
    }

    function openQuiltModal() {
      openModal('屋顶星星棉被晒架', (body, dlg) => {
        const renderContent = (msg = '') => {
          const quilt = state.features?.quilt || {};
          const w = weatherInfo(state);
          body.replaceChildren();
          const card = el('div', undefined, 'ws-dialog-card');
          card.append(
            el('strong', quilt.sunning ? '棉被正在阳光下晾晒' : (quilt.fresh ? '棉被刚晒好，蓬蓬松松的' : '棉被还没拿到屋顶晾晒')),
            el('p', `当前天气：${w.condition_label}${quilt.sunning ? ` · 已挂起晾晒（约余 ${quilt.remaining_sec || 0} 秒可收下）` : ''}`)
          );
          const acts = el('div', undefined, 'ws-dialog-actions');
          const actBtn = el('button', quilt.sunning ? '收下暖蓬蓬的棉被' : '晾出星星棉被', 'ws-dock-btn');
          actBtn.type = 'button';
          actBtn.onclick = () => chooseFacility(dlg, quilt.sunning ? 'collect_quilt' : 'sun_quilt');
          acts.append(actBtn);
          acts.hidden = interactionMode === 'observe';
          body.append(card, acts);
          if (msg) body.append(el('p', msg, 'ws-feedback-line'));
        };
        renderContent();
      });
    }

    function openStrawberryModal() {
      openModal('庭院草莓种植圃', (body, dlg) => {
        const renderContent = (msg = '') => {
          const sb = state.features?.strawberry || {};
          body.replaceChildren();
          const card = el('div', undefined, 'ws-dialog-card');
          card.append(
            el('strong', `当前生长阶段：${sb.stage_label || '嫩苗'}`),
            el('p', `累计收获：${sb.harvested_total ?? 0} 颗 · 草莓篮库存：${sb.stock ?? 0} 颗${sb.rainy_watering ? ' · 雨天正在自动喝雨水' : ''}`)
          );
          const acts = el('div', undefined, 'ws-dialog-actions');
          const waterBtn = el('button', '浇一点清水', 'ws-dock-btn');
          waterBtn.type = 'button';
          waterBtn.onclick = () => chooseFacility(dlg, 'water_strawberries');
          const harvestBtn = el('button', '采摘红草莓', 'ws-dock-btn');
          harvestBtn.type = 'button';
          harvestBtn.onclick = () => chooseFacility(dlg, 'harvest_strawberries');
          acts.append(waterBtn, harvestBtn);
          acts.hidden = interactionMode === 'observe';
          body.append(card, acts);
          if (msg) body.append(el('p', msg, 'ws-feedback-line'));
        };
        renderContent();
      });
    }

    function openHouseSignModal() {
      openModal('星糖之家 · 小院导览', (body, dlg) => {
        const feat = state.features || {};
        const by = backyardInfo(state);
        const bm = basementInfo(state);
        const card = el('div', undefined, 'ws-dialog-card');
        card.append(
          el('strong', '门口木牌：星糖之家（六区庄园）'),
          el('p', '两层暖木坡顶小楼 + 屋顶晒被台 + 地下室地窖 + 桂花猫猫前院 + 后院 24 格农耕园。'),
          el('p', `小猫：${feat.cat?.name || '小团子'}（好感 ${feat.cat?.affection ?? 0}） · 金桂存罐：${feat.osmanthus?.stock ?? 0} · 草莓篮：${feat.strawberry?.stock ?? 0}`),
          el('p', `后院菜畦：在种 ${by.planted_count ?? 0} 块（成熟 ${by.mature_count ?? 0}） · 地下室存货：${bm.used ?? 0}/${bm.capacity || 200} 件`)
        );
        const acts = el('div', undefined, 'ws-dialog-actions');
        for (const zid of ZONE_ORDER) {
          const meta = ZONE_META[zid];
          const b = el('button', '看看 ' + meta.short, 'ws-city-chip' + (viewZoneId === zid ? ' is-active' : ''));
          b.type = 'button';
          b.onclick = () => {
            dlg.close();
            void browseZone(zid);
          };
          acts.append(b);
        }
        body.append(card, acts);
      });
    }

    function openBubbleDialog() {
      const snap = effectiveState();
      const ch = snap.character || {};
      const sl = snap.current_slice || {};
      openModal('星糖此刻的想法', body => {
        const c1 = el('div', undefined, 'ws-dialog-card');
        c1.append(el('strong', ch.name || '星糖'), el('p', ch.thought_bubble || '—'));
        if (sl.activity) {
          c1.append(el('p', `当前生活切片（${sl.slot_label || ''} · ${sl.title || ''}）：${sl.activity}`));
        }
        body.append(c1);
      });
    }

    function openPosterModal() {
      openModal('今日群日报画框', async body => {
        if (isMockMode()) {
          body.append(el('p', '模拟模式下不读取真实群日报海报。'));
          return;
        }
        body.append(el('p', '正在读取最近生成的群日报海报…'));
        try {
          const data = await api('/daily/insights');
          body.replaceChildren();
          const posters = data.posters || [];
          if (!posters.length) {
            body.append(el('p', '房间画框还是空的，还没有生成过群日报海报。'));
          } else {
            for (const p of posters.slice(0, 3)) {
              const card = el('div', undefined, 'ws-dialog-card');
              card.append(el('strong', p.filename || '群日报海报'));
              const img = el('img');
              img.src = p.url;
              img.alt = p.filename || '群日报海报';
              card.append(img);
              body.append(card);
            }
          }
          const acts = el('div', undefined, 'ws-dialog-actions');
          const go = el('button', '前往早报与海报工坊', 'ws-dock-btn');
          go.type = 'button';
          go.onclick = () => {
            body.closest('dialog')?.close();
            window.TulpaAdminHome?.navigate('plugin-hub');
          };
          acts.append(go);
          body.append(acts);
        } catch (err) {
          body.replaceChildren(el('p', '暂无法读取海报：' + err.message));
        }
      });
    }

    function openMemeModal() {
      openModal('星糖的梗图画架', async body => {
        const acts = el('div', undefined, 'ws-dialog-actions');
        const drawHere = el('button', '让星糖去画架画画', 'ws-dock-btn');
        drawHere.type = 'button';
        drawHere.onclick = () => {
          body.closest('dialog')?.close();
          doActivity('art_easel', 'drawing_meme', 180);
        };
        const go = el('button', '打开梗图工坊', 'ws-dock-btn');
        go.type = 'button';
        go.onclick = () => {
          body.closest('dialog')?.close();
          window.TulpaAdminHome?.navigate('plugin-hub');
        };
        acts.append(drawHere, go);

        if (isMockMode()) {
          body.append(el('p', '模拟模式：可直接让星糖走到画架前练习画画。'), acts);
          return;
        }
        try {
          const data = await api('/daily/meme-workshop');
          const card = el('div', undefined, 'ws-dialog-card');
          card.append(
            el('p', `可用梗图模板：${(data.templates || []).length} 套`),
            el('p', `本地暂存梗图作品：${data.temporary_count ?? 0} 张`)
          );
          body.append(card, acts);
        } catch {
          body.append(el('p', '让星糖到画架前找灵感，或者打开工坊制作新梗图吧~'), acts);
        }
      });
    }

    function openNotebookModal() {
      openModal('星糖的电脑桌与手账本', async body => {
        const acts = el('div', undefined, 'ws-dialog-actions');
        const sitBtn = el('button', '让星糖坐下记手账', 'ws-dock-btn');
        sitBtn.type = 'button';
        sitBtn.onclick = () => {
          body.closest('dialog')?.close();
          doActivity('computer_desk', 'writing_note', 180);
        };
        const notesShortcutBtn = el('button', '查看小纸条', 'ws-dock-btn');
        notesShortcutBtn.type = 'button';
        notesShortcutBtn.onclick = () => {
          body.closest('dialog')?.close();
          openNotesModal();
        };
        const chatBtn = el('button', '让星糖看群聊消息', 'ws-dock-btn');
        chatBtn.type = 'button';
        chatBtn.onclick = () => {
          body.closest('dialog')?.close();
          doActivity('computer_desk', 'typing_chat', 180);
        };
        const lifeBtn = el('button', '查看完整生活连续性', 'ws-dock-btn');
        lifeBtn.type = 'button';
        lifeBtn.onclick = () => {
          body.closest('dialog')?.close();
          window.TulpaAdminHome?.navigate('life');
        };
        acts.append(sitBtn, notesShortcutBtn, chatBtn, lifeBtn);

        if (isMockMode()) {
          body.append(el('p', '模拟模式：未读取真实长期记忆。'), acts);
          return;
        }
        try {
          const group = currentGroupId();
          const data = await api('/life' + (group ? '?group=' + encodeURIComponent(group) : ''));
          const memCard = el('div', undefined, 'ws-dialog-card');
          memCard.append(el('strong', '她的长期记忆'));
          const mems = data.self_memories || [];
          if (!mems.length) memCard.append(el('p', '她还没有记下自己的决定或经历。'));
          else mems.slice(0, 5).forEach(m => memCard.append(el('p', '· ' + m.summary)));
          body.append(memCard, acts);
        } catch (err) {
          body.append(el('p', '手账记录读取失败：' + err.message), acts);
        }
      });
    }

    function syncNoteInState(updated) {
      if (!updated || !Array.isArray(state.latest_notes)) return;
      const idx = state.latest_notes.findIndex(item => item.id === updated.id);
      if (idx >= 0) state.latest_notes[idx] = { ...state.latest_notes[idx], ...updated };
      state.unread_notes_count = state.latest_notes.filter(item => item && item.unread !== false).length;
    }

    function renderNoteCard(note, onReload) {
      const card = el('article', undefined, 'ws-note-card' + (note.unread ? ' is-unread' : ''));
      const meta = el('div', undefined, 'ws-note-meta');
      const statusText = note.reply_text ? '已回复' : (note.unread ? '未读' : '已读');
      const statusCls = 'ws-note-state' + (note.reply_text ? ' is-replied' : note.unread ? ' is-unread' : '');
      const place = ANCHOR_LABEL[note.anchor_id] || '小房间';
      const src = NOTE_SOURCE_LABEL[note.source] || '小纸条';
      meta.append(
        el('span', statusText, statusCls),
        el('span', `${src} · ${place}`),
        el('span', fmtTime(note.created_at))
      );

      const content = el('p', note.content || '', 'ws-note-content');
      card.append(meta, content);

      if (note.unread) {
        const readRow = el('div', undefined, 'ws-dialog-actions');
        const readBtn = el('button', '标记已读', 'ws-pill-btn');
        readBtn.type = 'button';
        readBtn.onclick = async () => {
          readBtn.disabled = true;
          try {
            if (isMockMode() || state._fallback) {
              note.unread = false;
              note.read_at = Math.floor(Date.now() / 1000);
              syncNoteInState(note);
              renderHud();
            } else {
              const updated = await api(`/world/notes/${note.id}/read`, 'POST', {});
              syncNoteInState(updated);
              await refreshState();
            }
            onReload();
          } catch (err) {
            readBtn.disabled = false;
            dockStatus.textContent = '标记已读失败：' + err.message;
          }
        };
        readRow.append(readBtn);
        card.append(readRow);
      }

      if (note.reply_text) {
        const box = el('div', undefined, 'ws-note-reply-box');
        box.append(
          el('strong', '你的回信：'),
          el('span', note.reply_text),
          el('div', fmtTime(note.replied_at), 'ws-log-time')
        );
        card.append(box);
        return card;
      }

      const form = el('form', undefined, 'ws-note-reply-form');
      const input = el('input', undefined, 'ws-note-input');
      input.type = 'text';
      input.maxLength = 200;
      input.placeholder = '给星糖写一句回信（最多200字）…';

      const deepLabel = el('label', undefined, 'ws-llm-toggle');
      const deepCheck = el('input');
      deepCheck.type = 'checkbox';
      deepCheck.checked = Boolean(llmCheckbox?.checked);
      deepLabel.append(deepCheck, el('span', '深度回信'));

      const sendBtn = el('button', '回信', 'ws-dock-btn');
      sendBtn.type = 'submit';
      const replyFeedback = el('p', '', 'ws-feedback-line');
      replyFeedback.hidden = true;

      form.addEventListener('submit', async evt => {
        evt.preventDefault();
        if (interactionMode === 'observe' || journey) return;
        audioUnlocked = true;
        const text = input.value.trim();
        if (!text) {
          replyFeedback.textContent = '回信内容不能为空。';
          replyFeedback.classList.add('is-error');
          replyFeedback.hidden = false;
          return;
        }
        sendBtn.disabled = true;
        replyFeedback.hidden = true;
        replyFeedback.classList.remove('is-error');
        try {
          let starReply = '';
          if (isMockMode() || state._fallback) {
            note.unread = false;
            note.read_at = note.read_at || Math.floor(Date.now() / 1000);
            note.reply_text = text;
            note.replied_at = Math.floor(Date.now() / 1000);
            starReply = '收到主人写的回信啦，我会好好收进糖罐里的~';
            syncNoteInState(note);
            renderHud();
          } else {
            if (note.unread) {
              const marked = await api(`/world/notes/${note.id}/read`, 'POST', {});
              syncNoteInState(marked);
            }
            const localOnly = !deepCheck.checked;
            const payload = { reply_text: text, local_only: localOnly, group_id: currentGroupId() };
            if (!localOnly) payload.request_id = makeRequestId();
            const res = await api(`/world/notes/${note.id}/reply`, 'POST', payload);
            if (res.note) syncNoteInState(res.note);
            starReply = res.star_reply || '看到主人回复啦~';
            await refreshState();
          }
          localOverride = {
            until: Date.now() + 8000,
            character: { pose: 'reading_reply', thought_bubble: starReply, bubble_source: 'override' },
          };
          targetPose = 'reading_reply';
          updateBubbleText(effectiveState());
          dockStatus.textContent = `星糖正在读你的回信：${starReply}`;
          onReload(starReply);
        } catch (err) {
          sendBtn.disabled = false;
          replyFeedback.textContent = '回信未送达：' + err.message;
          replyFeedback.classList.add('is-error');
          replyFeedback.hidden = false;
        }
      });

      form.append(input, deepLabel, sendBtn);
      if (interactionMode === 'follow') card.append(form, replyFeedback);
      return card;
    }

    function openNotesModal() {
      openModal('星糖的桌面便利贴', async body => {
        let notesList = [];
        let hasMore = false;
        let nextBeforeId = 0;
        let bannerText = '';

        async function fetchPage(beforeId, append) {
          if (isMockMode() || state._fallback) {
            notesList = [...(state.latest_notes || [])];
            hasMore = false;
            nextBeforeId = 0;
            renderList();
            return;
          }
          const qs = beforeId ? `?limit=20&before_id=${beforeId}` : '?limit=20';
          const data = await api('/world/notes' + qs);
          const pageItems = Array.isArray(data.items) ? data.items : (Array.isArray(data.notes) ? data.notes : []);
          notesList = append ? notesList.concat(pageItems) : pageItems;
          hasMore = Boolean(data.has_more);
          nextBeforeId = Number(data.next_before_id || 0);
          if (data.unread_count !== undefined || data.unread_notes_count !== undefined) {
            state.unread_notes_count = Number(data.unread_count ?? data.unread_notes_count ?? 0);
            renderHud();
          }
          renderList();
        }

        function renderList() {
          body.replaceChildren();
          const unreadNow = notesList.filter(n => n.unread).length;
          const summary = el('div', undefined, 'ws-note-summary');
          summary.append(
            el('span', `当前共 ${notesList.length} 张纸条 · 未读 ${unreadNow} 张`),
            el('span', isMockMode() || state._fallback ? '离线预览模式' : '主人回信保存在私人成长记忆中')
          );
          body.append(summary);
          if (bannerText) {
            body.append(el('p', `星糖回应：「${bannerText}」`, 'ws-feedback-line'));
          }
          if (!notesList.length) {
            body.append(el('p', '桌面现在干干净净的，等星糖有想对你说的小心思时就会给你留纸条~'));
            return;
          }
          for (const item of notesList) {
            body.append(renderNoteCard(item, replyNote => {
              if (replyNote) bannerText = replyNote;
              void fetchPage(0, false);
            }));
          }
          if (hasMore && nextBeforeId > 0) {
            const acts = el('div', undefined, 'ws-dialog-actions');
            const moreBtn = el('button', '加载更早的纸条', 'ws-pill-btn');
            moreBtn.type = 'button';
            moreBtn.onclick = () => {
              moreBtn.disabled = true;
              void fetchPage(nextBeforeId, true);
            };
            acts.append(moreBtn);
            body.append(acts);
          }
        }

        body.append(el('p', '正在整理桌面上的小纸条…'));
        try {
          await fetchPage(0, false);
        } catch (err) {
          body.replaceChildren(el('p', '读取便利贴失败：' + err.message, 'ws-feedback-line is-error'));
        }
      });
    }

    function openAutonomyModal() {
      openModal('星糖的自主生活开关', body => {
        const renderContent = (feedbackMsg = '', isErr = false) => {
          body.replaceChildren();
          const auto = autonomyInfo(state);
          const catalog = Array.isArray(state.items_catalog) && state.items_catalog.length ? state.items_catalog : FALLBACK_ITEMS;
          const craveItem = catalog.find(i => i.item_id === auto.craving_item);
          const reasonDesc = AUTONOMY_REASON_LABEL[auto.reason] || auto.reason || '准备就绪';

          const statusCard = el('div', undefined, 'ws-dialog-card');
          statusCard.append(
            el('strong', `当前状态：${auto.enabled ? reasonDesc : '已关闭自主思考'}`),
            el('p', `今日思考次数：${auto.calls_today} / ${auto.daily_llm_cap} 次 · 上次活动：${auto.last_tick_at ? fmtTime(auto.last_tick_at) : '今日尚未触发'}`),
            el('p', `今日打算：${auto.daily_intention || '暂时还没有定下今日小目标'}`),
            el('p', `此刻想吃：${craveItem ? `${craveItem.name}（投喂可得双倍羁绊）` : '暂未指定想吃的茶点'}`)
          );

          const formCard = el('div', undefined, 'ws-dialog-card');
          const row1 = el('label', undefined, 'ws-form-row');
          const enabledBox = el('input');
          enabledBox.type = 'checkbox';
          enabledBox.checked = auto.enabled;
          row1.append(el('span', '开启房间自主生活（按冷却自动决定活动）'), enabledBox);

          const row2 = el('label', undefined, 'ws-form-row');
          const notesBox = el('input');
          notesBox.type = 'checkbox';
          notesBox.checked = auto.proactive_notes_enabled;
          row2.append(el('span', '允许星糖主动留下小纸条'), notesBox);

          const row3 = el('label', undefined, 'ws-form-row');
          const cooldownInput = el('input', undefined, 'ws-form-num');
          cooldownInput.type = 'number';
          cooldownInput.min = '30';
          cooldownInput.max = '360';
          cooldownInput.step = '15';
          cooldownInput.value = String(auto.cooldown_minutes);
          row3.append(el('span', '自主思考冷却间隔（30–360 分钟）'), cooldownInput);

          const row4 = el('label', undefined, 'ws-form-row');
          const capInput = el('input', undefined, 'ws-form-num');
          capInput.type = 'number';
          capInput.min = '1';
          capInput.max = '24';
          capInput.step = '1';
          capInput.value = String(auto.daily_llm_cap);
          row4.append(el('span', '每日思考次数上限（1–24 次）'), capInput);

          formCard.append(row1, row2, row3, row4);

          const acts = el('div', undefined, 'ws-dialog-actions');
          const saveBtn = el('button', '保存自主设置', 'ws-dock-btn');
          saveBtn.type = 'button';
          saveBtn.onclick = async () => {
            audioUnlocked = true;
            const cooldown = Math.max(30, Math.min(360, Math.round(Number(cooldownInput.value) || 90)));
            const cap = Math.max(1, Math.min(24, Math.round(Number(capInput.value) || 8)));
            const settingsPayload = {
              enabled: Boolean(enabledBox.checked),
              proactive_notes_enabled: Boolean(notesBox.checked),
              cooldown_minutes: cooldown,
              daily_llm_cap: cap,
            };
            saveBtn.disabled = true;
            try {
              if (isMockMode() || state._fallback) {
                state.autonomy = {
                  ...(state.autonomy || {}),
                  ...settingsPayload,
                  settings: { ...(state.autonomy?.settings || {}), ...settingsPayload },
                  eligible: settingsPayload.enabled,
                  reason: settingsPayload.enabled ? 'local_preview' : 'disabled',
                };
                renderHud();
                renderContent('模拟模式：已更新本地设置预览。');
                return;
              }
              await api('/world/autonomy/settings', 'POST', settingsPayload);
              await refreshState();
              renderContent('自主生活设置已保存。');
            } catch (err) {
              saveBtn.disabled = false;
              renderContent('保存设置失败：' + err.message, true);
            }
          };

          const tickBtn = el('button', '现在思考一次', 'ws-dock-btn');
          tickBtn.type = 'button';
          tickBtn.disabled = interactionMode === 'observe';
          tickBtn.onclick = async () => {
            if (interactionMode === 'observe' || journey) return;
            audioUnlocked = true;
            tickBtn.disabled = true;
            try {
              if (isMockMode() || state._fallback) {
                const tile = map?.anchors?.window_nook?.tile || [8, 3];
                state.character = {
                  ...state.character,
                  anchor_id: 'window_nook',
                  tile,
                  pose: 'pondering',
                  thought_bubble: '决定先在窗边想想今天要画什么好呀~',
                  bubble_source: 'autonomy',
                };
                if (state.autonomy?.state) {
                  state.autonomy.state.llm_calls_today = (state.autonomy.state.llm_calls_today || 0) + 1;
                  state.autonomy.state.daily_intention = '画一张可可爱爱的小房间日记';
                  state.autonomy.state.craving_item = 'hot_cocoa';
                  state.autonomy.state.last_tick_at = Math.floor(Date.now() / 1000);
                }
                applyTargetFromState(state, false);
                playSfx('chime');
                renderHud();
                renderContent('模拟自主思考完成：星糖决定先去窗边待一会儿。');
                return;
              }
              const res = await api('/world/autonomy/tick', 'POST', { force: true });
              if (res.state) {
                applyActionSnapshot(res.state);
                syncServerTransitions(state);
                applyTargetFromState(state, false);
                renderHud();
              }
              if (res.executed) {
                playSfx(res.note_created ? 'note' : 'chime');
                const thought = res.decision?.thought || '已更新小房间活动';
                renderContent(`思考完成：${thought}${res.note_created ? '（并留了一张新纸条）' : ''}`);
              } else {
                const why = AUTONOMY_REASON_LABEL[res.reason] || res.reason || '当前不满足触发条件';
                renderContent(`未能执行：${why}`, true);
              }
            } catch (err) {
              tickBtn.disabled = false;
              renderContent('手动触发思考失败：' + err.message, true);
            }
          };

          acts.append(saveBtn, tickBtn);
          body.append(statusCard, formCard, acts);
          if (feedbackMsg) {
            body.append(el('p', feedbackMsg, 'ws-feedback-line' + (isErr ? ' is-error' : '')));
          }
        };
        renderContent();
      });
    }

    function openSeasonModal() {
      openModal('小世界四季切换与风物', body => {
        const renderContent = (feedbackMsg = '', isErr = false) => {
          body.replaceChildren();
          const s = seasonInfo(state);
          const card = el('div', undefined, 'ws-dialog-card');
          card.append(
            el('strong', `当前季节：${s.season_label} · ${s.theme_hint}${s.mode === 'auto' ? '（随现实月份）' : '（手动预览）'}`),
            el('p', SEASON_DESC[s.season] || ''),
            el('p', `现实北京时间所属季节：${s.auto_season_label}。切换季节后，庭院植被、房屋外观、屋顶雪景、室内软装与星糖配饰都会一起变化~`)
          );

          const acts = el('div', undefined, 'ws-dialog-actions');
          const options = [
            ['auto', `自动（${s.auto_season_label}）`],
            ['spring', '春季 · 桃花青团'],
            ['summer', '夏季 · 竹帘荷花'],
            ['autumn', '秋季 · 金桂红枫'],
            ['winter', '冬季 · 红泥暖炉'],
          ];
          for (const [mode, label] of options) {
            const btn = el('button', label, 'ws-city-chip' + (s.mode === mode ? ' is-active' : ''));
            btn.type = 'button';
            btn.onclick = async () => {
              audioUnlocked = true;
              if (isMockMode() || state._fallback) {
                const eff = mode === 'auto' ? s.auto_season : mode;
                state.season = {
                  season: eff,
                  season_label: SEASON_LABEL[eff],
                  mode,
                  auto_season: s.auto_season,
                  auto_season_label: s.auto_season_label,
                  theme_hint: SEASON_HINT[eff],
                };
                seedAmbientParticles(viewZoneId, eff);
                playSfx('chime');
                renderHud();
                showStatus(`已切换为${mode === 'auto' ? '自动季节' : SEASON_LABEL[eff] + '预览'}！`, false, true);
                renderContent(`模拟模式已切换至：${label}`);
                return;
              }
              btn.disabled = true;
              try {
                const snap = await api('/world/season', 'POST', { mode });
                applyActionSnapshot(snap);
                syncServerTransitions(state);
                applyTargetFromState(state, false);
                seedAmbientParticles(viewZoneId, seasonInfo(state).season);
                playSfx('chime');
                renderHud();
                showStatus(`已切换至${mode === 'auto' ? '跟随现实季节' : SEASON_LABEL[seasonInfo(state).season] + '预览'}！`, false, true);
                renderContent(`季节已更新为：${seasonInfo(state).season_label}（${mode === 'auto' ? '自动' : '手动'}）`);
              } catch (err) {
                btn.disabled = false;
                renderContent('切换季节失败：' + err.message, true);
              }
            };
            acts.append(btn);
          }
          body.append(card, acts);
          if (feedbackMsg) {
            body.append(el('p', feedbackMsg, 'ws-feedback-line' + (isErr ? ' is-error' : '')));
          }
        };
        renderContent();
      });
    }

    function openBackyardPlotModal(initialSlotId = 1) {
      openModal('后院·星露谷 24 格农耕园', (body, dlg) => {
        if (dlg?.classList) dlg.classList.add('ws-town-dialog');
        let selectedSlotId = Number(initialSlotId || 1);

        const renderContent = (msg = '', isErr = false) => {
          body.replaceChildren();
          const by = backyardInfo(state);
          const bm = basementInfo(state);
          const inv = bm.inventory || {};
          const plots = Array.isArray(by.plots) ? by.plots : [];
          const curSlot = plots.find(p => p.slot_id === selectedSlotId) || plots[0] || { slot_id: 1, unlocked: false };
          selectedSlotId = curSlot.slot_id || 1;
          const runAct = async (payload, fallbackSfx = 'water') => {
            try {
              const r = await runWorldPost('/world/manor/backyard', payload, fallbackSfx, () => simulateMockBackyard(payload));
              renderContent(r?.line || '完成~', r?.accepted === false);
            } catch (e) {
              renderContent(e.message, true);
            }
          };

          const topActs = el('div', undefined, 'ws-town-hero');
          const lockedLeft = plots.filter(p => !p.unlocked).length;
          topActs.append(
            el('div', `已开垦 ${plots.filter(p => p.unlocked).length}/24 · 已播种 ${plots.filter(p => p.crop_id).length} · 待收获 ${plots.filter(p => p.stage >= 3).length}`, 'ws-town-hero-main'),
            el('div', `发条洒水器：${by.sprinkler_active ? '自动洒水运转中' : '休眠中'} · 收获时每株自动回落 1 包种子`, 'ws-town-hero-sub')
          );
          const batchBtns = el('div', undefined, 'ws-town-actions');
          const mkActBtn = (label, cls, fn) => {
            const b = el('button', label, cls);
            b.type = 'button';
            b.onclick = fn;
            return b;
          };
          batchBtns.append(
            mkActBtn('一键全部浇水', 'ws-pill-btn', () => void runAct({ action: 'water_all' }, 'water')),
            mkActBtn('一键收获进地窖', 'ws-pill-btn', () => void runAct({ action: 'harvest_all' }, 'eat')),
            mkActBtn(by.sprinkler_active ? '关闭洒水器' : '开启发条洒水器', 'ws-city-chip' + (by.sprinkler_active ? ' is-active' : ''), () => void runAct({ action: 'toggle_sprinkler' }, 'water')),
            mkActBtn('木棚补充种子', 'ws-city-chip', () => void runAct({ action: 'restock_seeds' }, 'note')),
            mkActBtn('木蜂箱取蜜', 'ws-city-chip', () => void runAct({ action: 'collect_honey' }, 'gacha')),
            mkActBtn('摇晃四季果树', 'ws-city-chip', () => void runAct({ action: 'shake_orchard' }, 'windchime')),
            mkActBtn('堆肥施肥加速', 'ws-city-chip', () => void runAct({ action: 'compost_boost' }, 'water'))
          );
          if (lockedLeft > 0) {
            batchBtns.append(mkActBtn(`开垦全部空地(${lockedLeft})`, 'ws-city-chip', () => void runAct({ action: 'unlock_all_starter' }, 'water')));
          }
          topActs.append(batchBtns);
          body.append(topActs);

          const grid = el('div', undefined, 'ws-crop-grid');
          for (const p of plots) {
            const tileBtn = el('button', undefined, 'ws-crop-tile' + (p.slot_id === selectedSlotId ? ' is-active' : '') + (p.stage >= 3 ? ' is-mature' : ''));
            tileBtn.type = 'button';
            const badgeText = !p.unlocked ? '未垦' : p.crop_id ? (p.stage >= 3 ? `${p.crop_name}` : `${p.crop_name} (${p.stage_label || p.stage})`) : '空田';
            tileBtn.append(el('strong', `#${p.slot_id}`), el('span', badgeText));
            tileBtn.onclick = () => {
              selectedSlotId = p.slot_id;
              renderContent();
            };
            grid.append(tileBtn);
          }
          body.append(grid);

          const detail = el('div', undefined, 'ws-dialog-card');
          detail.append(el('strong', `第 ${curSlot.slot_id} 块田垄 · ${!curSlot.unlocked ? '待翻土开垦' : curSlot.crop_id ? `${curSlot.crop_name}（${curSlot.stage_label || ''}）` : '已开垦空田'}`));
          const slotActs = el('div', undefined, 'ws-dialog-actions');
          if (!curSlot.unlocked) {
            slotActs.append(mkActBtn('免费挥锄开垦此田垄', 'ws-pill-btn', () => void runAct({ action: 'till', slot_id: curSlot.slot_id }, 'water')));
          } else if (!curSlot.crop_id) {
            for (const crop of by.crops || []) {
              const seedOwned = Number(inv[crop.seed_id] || 0);
              const plantBtn = el('button', `播种${crop.name}（余 ${seedOwned} 包）`, 'ws-city-chip');
              plantBtn.type = 'button';
              plantBtn.disabled = seedOwned <= 0;
              plantBtn.onclick = () => void runAct({ action: 'plant', slot_id: curSlot.slot_id, crop_id: crop.crop_id }, 'note');
              slotActs.append(plantBtn);
            }
          } else {
            if (!curSlot.watered && curSlot.stage < 3) {
              slotActs.append(mkActBtn('提井水浇灌', 'ws-pill-btn', () => void runAct({ action: 'water', slot_id: curSlot.slot_id }, 'water')));
            }
            if (curSlot.stage >= 3) {
              slotActs.append(mkActBtn('收获送入地下室', 'ws-pill-btn', () => void runAct({ action: 'harvest', slot_id: curSlot.slot_id }, 'eat')));
            }
            if (curSlot.watered && curSlot.stage < 3) {
              detail.append(el('p', `已浇水正在生长中（剩余约 ${curSlot.remaining_sec ?? 60} 秒 进入下一阶段）~`));
            }
          }
          detail.append(slotActs);
          body.append(detail);
          if (msg) body.append(el('p', msg, 'ws-feedback-line' + (isErr ? ' is-error' : '')));
        };
        renderContent();
      });
    }

    function openBasementModal() {
      openModal('地下室·实体地窖仓储与发酵坊', (body, dlg) => {
        if (dlg?.classList) dlg.classList.add('ws-town-dialog');
        const renderContent = (msg = '', isErr = false) => {
          body.replaceChildren();
          const cells = iconCells();
          const bm = basementInfo(state);
          const inv = bm.inventory || {};
          const itemNames = bm.item_names || ITEM_NAME_ZH;
          const totalItems = Number(bm.used ?? Object.values(inv).reduce((a, b) => a + Number(b || 0), 0));
          const lv = bm.rack_levels || {};
          const runCellar = async (payload, fallbackSfx = 'eat') => {
            try {
              const r = await runWorldPost('/world/manor/backyard', payload, fallbackSfx, () => simulateMockBackyard(payload));
              renderContent(r?.line || '完成~', r?.accepted === false);
            } catch (e) {
              renderContent(e.message, true);
            }
          };

          const hero = el('div', undefined, 'ws-town-hero');
          hero.append(
            el('div', `地下室存货：${totalItems} / ${bm.capacity || 200} 件`, 'ws-town-hero-main'),
            el('div', `鲜果种子架 ${lv.crop_rack_stage ?? 0}档 · 烘焙备料架 ${lv.material_rack_stage ?? 0}档 · 点心柜 ${lv.pastry_rack_stage ?? 0}档 · 发酵架 ${lv.ferment_rack_stage ?? 0}档`, 'ws-town-hero-sub')
          );
          if ((bm.capacity || 200) < (bm.capacity_max || 1000)) {
            const heroActs = el('div', undefined, 'ws-town-actions');
            const upBtn = el('button', '加装原木货架扩容 (+100格)', 'ws-city-chip');
            upBtn.type = 'button';
            upBtn.onclick = () => void runCellar({ action: 'upgrade_basement' }, 'gacha');
            heroActs.append(upBtn);
            hero.append(heroActs);
          }
          body.append(hero);

          body.append(el('div', '四座铜箍橡木发酵桶（陈酿莓果酱、香草芝士与桂花蜜酿）', 'ws-town-section-title'));
          const barrelGrid = el('div', undefined, 'ws-town-grid');
          for (const barrel of bm.ferment_slots || []) {
            const card = el('div', undefined, 'ws-town-card' + (barrel.status === 'ready' ? ' is-active' : ''));
            const head = el('div', undefined, 'ws-town-card-head');
            const title = el('div', undefined, 'ws-town-card-title');
            title.append(pxIcon('ferment_barrel' in cells ? 'ferment_barrel' : 'star', cells, true), el('span', `#${barrel.barrel_id} 橡木发酵桶`));
            const tag = barrel.status === 'ready' ? '可开启收获' : barrel.status === 'fermenting' ? `剩余 ${barrel.remaining_sec || 0}s` : '空闲';
            head.append(title, el('span', tag, 'ws-town-chip' + (barrel.status === 'ready' ? ' is-ok' : '')));
            const acts = el('div', undefined, 'ws-town-actions');
            if (barrel.status === 'ready') {
              const colBtn = el('button', `取出【${barrel.recipe_name || barrel.recipe_id}】`, 'ws-pill-btn');
              colBtn.type = 'button';
              colBtn.onclick = () => void runCellar({ action: 'ferment_collect', slot_id: barrel.barrel_id }, 'eat');
              acts.append(colBtn);
            } else if (barrel.status === 'empty') {
              for (const rec of bm.ferment_recipes || []) {
                const startBtn = el('button', `酿 ${rec.name}`, 'ws-city-chip');
                startBtn.type = 'button';
                startBtn.onclick = () => void runCellar({ action: 'ferment_start', slot_id: barrel.barrel_id, recipe_id: rec.recipe_id }, 'chime');
                acts.append(startBtn);
              }
            }
            card.append(head, el('p', barrel.recipe_name ? `当前配方：${barrel.recipe_name}` : '闲置木桶，可投放草莓/鲜奶香草/蜂蜜金麦开始陈酿。', 'ws-town-desc'), acts);
            barrelGrid.append(card);
          }
          body.append(barrelGrid);

          const treats = Array.isArray(bm.treats) && bm.treats.length
            ? bm.treats
            : Object.entries(inv)
                .filter(([k, cnt]) => Number(cnt) > 0 && ['star_cookie', 'strawberry_pie', 'honey_pancake', 'blueberry_tart', 'osmanthus_roll', 'royal_tea_box', 'fermented_jam', 'alpine_cheese', 'osmanthus_wine', 'raw_strawberry', 'raw_blueberry', 'raw_honey'].includes(k))
                .map(([item_id, count]) => ({ item_id, name: itemNames[item_id] || item_id, count }));
          if (treats.length) {
            body.append(el('div', '现做茶点与地窖特产（直接端到 1F 茶吧投喂星糖）', 'ws-town-section-title'));
            const treatActs = el('div', undefined, 'ws-town-actions');
            for (const tr of treats) {
              const btn = el('button', `端出 ${tr.name} (×${tr.count})`, 'ws-city-chip');
              btn.type = 'button';
              btn.onclick = () => void runCellar({ action: 'serve_treat', recipe_id: tr.item_id }, 'eat');
              treatActs.append(btn);
            }
            body.append(treatActs);
          }

          body.append(el('div', '地窖货架与手作茶点投喂（所有收获与烘焙成品都会按品类摆上实体木架）', 'ws-town-section-title'));
          const invGrid = el('div', undefined, 'ws-inv-grid');
          const entries = Object.entries(inv).filter(([, count]) => Number(count) > 0);
          if (!entries.length) {
            invGrid.append(el('p', '货架空空如也，去后院菜园收获或摇晃四季果树吧~'));
          } else {
            for (const [key, count] of entries) {
              const cell = el('div', undefined, 'ws-inv-cell');
              cell.append(el('strong', itemNames[key] || ITEM_NAME_ZH[key] || key), el('span', `库存 ×${count}`));
              invGrid.append(cell);
            }
          }
          body.append(invGrid);
          if (msg) body.append(el('p', msg, 'ws-feedback-line' + (isErr ? ' is-error' : '')));
        };
        renderContent();
      });
    }

    function openGachaModal() {
      openModal('1F 糖果扭蛋机与小摆件收藏', body => {
        const gacha = state.features?.gacha || { free_remaining: 2, collected_count: 0, recent_prizes: [] };
        const remain = gacha.free_remaining ?? 2;
        const collected = gacha.collected_count ?? 0;
        const recent = Array.isArray(gacha.recent_prizes) ? gacha.recent_prizes : [];

        const card = el('div', undefined, 'ws-dialog-card');
        card.append(
          el('strong', `今日剩余免费扭蛋币：${remain} 枚（已收集 ${collected} / 12 款中式小摆件）`),
          el('p', remain > 0 ? '投一枚硬币转一转，每次可收获随机纪念小物与 +5 羁绊经验~' : '今天的免费硬币已经用完啦，明天再来转新的小宝贝吧~')
        );
        const grid = el('div', undefined, 'ws-gacha-grid');
        if (!recent.length) {
          grid.append(el('span', '还没有扭出摆件呢，快来试试第一枚硬币~', 'ws-log-time'));
        } else {
          for (const prize of recent) {
            grid.append(el('span', `${prize}`, 'ws-gacha-chip'));
          }
        }
        card.append(grid);

        const acts = el('div', undefined, 'ws-dialog-actions');
        const spinBtn = el('button', remain > 0 ? '投币扭一颗！（+5 羁绊）' : '今天已扭完（明天再来）', 'ws-dock-btn');
        spinBtn.type = 'button';
        spinBtn.disabled = remain <= 0;
        spinBtn.onclick = () => chooseFacility(body.closest('dialog'), 'spin_gacha');
        acts.append(spinBtn);
        acts.hidden = interactionMode === 'observe';
        body.append(card, acts);
      });
    }

    function openWeatherModal() {
      openModal('现实天气同步设置', body => {
        const renderContent = (feedbackMsg = '', isErr = false) => {
          body.replaceChildren();
          const w = weatherInfo(state);
          const tempStr = w.temperature_c !== null && w.temperature_c !== undefined ? `${w.temperature_c} ℃` : '—';
          const appStr = w.apparent_c !== null && w.apparent_c !== undefined ? `${w.apparent_c} ℃` : '—';
          const humStr = w.humidity !== null && w.humidity !== undefined ? `${w.humidity}%` : '—';
          const windStr = w.wind_kmh !== null && w.wind_kmh !== undefined ? `${w.wind_kmh} km/h` : '—';

          const card = el('div', undefined, 'ws-dialog-card');
          card.append(
            pixelLabel(el('strong'), w.enabled ? WEATHER_ICON[w.condition] || 'weather_sun' : 'weather_cloud',
              `${w.city_name} · ${w.condition_label}（${tempStr}）`, iconCells()),
            el('p', `体感 ${appStr} · 湿度 ${humStr} · 风速 ${windStr}`),
            el('p', `同步时间：${w.fetched_at ? fmtTime(w.fetched_at) : '尚未联网同步'} · 来源：${w.source}`)
          );
          if (w.error) {
            card.append(el('p', '最近同步提示：' + w.error, 'ws-feedback-line is-error'));
          }

          const cfgCard = el('div', undefined, 'ws-dialog-card');
          const rowEnable = el('label', undefined, 'ws-form-row');
          const enableBox = el('input');
          enableBox.type = 'checkbox';
          enableBox.checked = w.enabled;
          rowEnable.append(el('span', '开启与现实天气同步（窗外天空与雨水/雪花随现实变化）'), enableBox);

          const rowCity = el('label', undefined, 'ws-form-row');
          const cityInput = el('input', undefined, 'ws-note-input');
          cityInput.type = 'text';
          cityInput.maxLength = 40;
          cityInput.value = w.city_name;
          cityInput.placeholder = '输入城市名，如 上海 / 北京 / 杭州 / 东京';
          rowCity.append(el('span', '目标城市'), cityInput);

          const chips = el('div', undefined, 'ws-city-chips');
          for (const city of WEATHER_PRESET_CITIES) {
            const chip = el('button', city, 'ws-city-chip' + (city === w.city_name ? ' is-active' : ''));
            chip.type = 'button';
            chip.onclick = () => {
              cityInput.value = city;
            };
            chips.append(chip);
          }

          cfgCard.append(rowEnable, rowCity, chips);

          const acts = el('div', undefined, 'ws-dialog-actions');
          const saveBtn = el('button', '保存并同步天气', 'ws-dock-btn');
          saveBtn.type = 'button';
          saveBtn.onclick = async () => {
            audioUnlocked = true;
            const city = cityInput.value.trim() || '北京';
            const enabled = Boolean(enableBox.checked);
            if (isMockMode() || state._fallback) {
              state.weather = {
                ...w,
                enabled,
                city_name: city,
                fetched_at: Math.floor(Date.now() / 1000),
                source: 'mock',
                error: '',
              };
              syncDerivedFeaturesFromWeather();
              renderHud();
              renderContent('模拟模式：已更新本地城市天气预览。');
              return;
            }
            saveBtn.disabled = true;
            try {
              const updated = await api('/world/weather', 'POST', {
                enabled,
                city_name: city,
                refresh_now: enabled,
              });
              state.weather = updated;
              syncDerivedFeaturesFromWeather();
              renderHud();
              renderContent(updated.error ? `已保存城市；同步提示：${updated.error}` : `已同步 ${updated.city_name} 天气：${updated.condition_label}`);
            } catch (err) {
              saveBtn.disabled = false;
              renderContent('保存天气设置失败：' + err.message, true);
            }
          };

          const refreshBtn = el('button', '立即刷新天气', 'ws-dock-btn');
          refreshBtn.type = 'button';
          refreshBtn.onclick = async () => {
            audioUnlocked = true;
            if (isMockMode() || state._fallback) {
              const curIdx = WEATHER_CONDITIONS.findIndex(([id]) => id === w.condition);
              const [nextId, nextLabel] = WEATHER_CONDITIONS[(curIdx + 1) % WEATHER_CONDITIONS.length];
              state.weather = {
                ...w,
                enabled: true,
                condition: nextId,
                condition_label: nextLabel,
                temperature_c: nextId === 'snowy' ? -1 : nextId === 'sunny' ? 21 : 15,
                source: 'mock',
              };
              syncDerivedFeaturesFromWeather();
              renderHud();
              renderContent(`模拟天气切换为：${nextLabel}`);
              return;
            }
            refreshBtn.disabled = true;
            try {
              const updated = await api('/world/weather', 'POST', { refresh_now: true });
              state.weather = updated;
              syncDerivedFeaturesFromWeather();
              renderHud();
              renderContent(updated.error ? `刷新提示：${updated.error}` : `已更新：${updated.city_name} · ${updated.condition_label}`);
            } catch (err) {
              refreshBtn.disabled = false;
              renderContent('刷新天气失败：' + err.message, true);
            }
          };

          acts.append(saveBtn, refreshBtn);

          if (isMockMode() || state._fallback) {
            const simRow = el('div', undefined, 'ws-city-chips');
            for (const [cid, clabel] of WEATHER_CONDITIONS) {
              const b = pixelLabel(el('button', undefined, 'ws-city-chip' + (w.condition === cid ? ' is-active' : '')),
                WEATHER_ICON[cid] || 'weather_sun', clabel, iconCells());
              b.type = 'button';
              b.onclick = () => {
                state.weather = {
                  ...w,
                  enabled: true,
                  condition: cid,
                  condition_label: clabel,
                  temperature_c: cid === 'snowy' ? 0 : cid === 'stormy' ? 14 : 20,
                  source: 'mock',
                };
                syncDerivedFeaturesFromWeather();
                renderHud();
                renderContent(`预览切换为 ${clabel}`);
              };
              simRow.append(b);
            }
            cfgCard.append(el('p', '模拟模式可直接点击切换窗外天气预览：', 'ws-log-time'), simRow);
          }

          body.append(card, cfgCard, acts);
          if (feedbackMsg) {
            body.append(el('p', feedbackMsg, 'ws-feedback-line' + (isErr ? ' is-error' : '')));
          }
        };
        renderContent();
      });
    }

    /* 主动画循环与多层级 Canvas 2D 绘制 */
    function updateCatAndPetals(dt, nowSec) {
      const reduced = prefersReducedMotion();
      if (viewZoneId === 'courtyard_01' && map?.npcs?.cat) {
        const spec = map.npcs.cat;
        const T = map.tile_size || 32;
        const [fx, fy] = map.assets?.tile_foot_px || [16, 26];
        const baseMood = state.lighting_phase === 'late_night'
          ? 'sleeping'
          : (nowSec < catNpc.happyUntil ? 'happy' : (state.features?.cat?.mood || 'rolling'));

        if (!catNpc.stepTo && catNpc.queue.length && !reduced) {
          const next = catNpc.queue.shift();
          catNpc.stepFrom = [...catNpc.tile];
          catNpc.stepTo = next;
          catNpc.progress = 0;
          catNpc.pose = next[0] < catNpc.tile[0] ? 'walk_left' : 'walk_right';
        }
        if (catNpc.stepTo) {
          catNpc.progress += dt * 1.8;
          if (catNpc.progress >= 1) {
            catNpc.tile = catNpc.stepTo;
            catNpc.px = catNpc.tile[0] * T + fx;
            catNpc.py = catNpc.tile[1] * T + fy;
            catNpc.stepFrom = null;
            catNpc.stepTo = null;
            catNpc.progress = 0;
            if (!catNpc.queue.length) catNpc.pose = baseMood;
          } else {
            catNpc.px = (catNpc.stepFrom[0] + (catNpc.stepTo[0] - catNpc.stepFrom[0]) * catNpc.progress) * T + fx;
            catNpc.py = (catNpc.stepFrom[1] + (catNpc.stepTo[1] - catNpc.stepFrom[1]) * catNpc.progress) * T + fy;
          }
        } else {
          catNpc.pose = baseMood;
          if (!reduced && nowSec >= catNpc.nextMoveAt && !['sleeping', 'happy'].includes(baseMood)) {
            const b = spec.roam_bounds || { x_min: 7, x_max: 12, y_min: 8, y_max: 12 };
            const candX = b.x_min + Math.floor(Math.random() * (b.x_max - b.x_min + 1));
            const candY = b.y_min + Math.floor(Math.random() * (b.y_max - b.y_min + 1));
            if (map.collision?.[candY]?.[candX] === 0 && !(candX === curTile[0] && candY === curTile[1])) {
              const p = findPath(map.collision, catNpc.tile, [candX, candY]);
              if (p.length && p.length <= 8) catNpc.queue = p;
            }
            catNpc.nextMoveAt = nowSec + 5 + Math.random() * 4;
          }
        }

        if (seasonInfo(state).season !== lastAmbientSeason || viewZoneId !== lastAmbientZone) {
          seedAmbientParticles(viewZoneId, seasonInfo(state).season);
        }
        const maxW = viewZoneId === 'courtyard_01' ? 632 : 504;
        const maxH = viewZoneId === 'courtyard_01' ? 468 : 340;
        for (let i = osmanthusPetals.length - 1; i >= 0; i--) {
          const p = osmanthusPetals[i];
          p.age += dt;
          if (p.burst && p.age >= p.ttl) {
            osmanthusPetals.splice(i, 1);
            continue;
          }
          if (!reduced) {
            if (p.kind === 'summer' && !p.burst) {
              p.x += Math.sin(nowSec * 1.4 + p.phase) * 9 * dt;
              p.y += Math.cos(nowSec * 1.8 + p.phase) * 6 * dt;
            } else {
              p.x += (p.vx + Math.sin(nowSec * 2.2 + p.phase) * 7) * dt;
              p.y += p.vy * dt;
              const treeBox = p.kind === 'autumn' && viewZoneId === 'courtyard_01';
              const resetY = treeBox ? 168 : maxH;
              if (!p.burst && p.y > resetY) {
                p.y = treeBox ? (74 + (i % 5) * 6) : (32 + ((i * 19) % 40));
                p.x = treeBox ? (38 + ((i * 19 + Math.floor(nowSec * 3)) % 88)) : (24 + ((i * 59 + Math.floor(nowSec * 11)) % (maxW - 36)));
              }
            }
          }
        }
      } else if (viewZoneId === 'rooftop_01' || viewZoneId === 'backyard_01') {
        const sNow = seasonInfo(state).season;
        if (sNow !== lastAmbientSeason || viewZoneId !== lastAmbientZone) {
          seedAmbientParticles(viewZoneId, sNow);
        }
        const maxW = viewZoneId === 'backyard_01' ? 620 : 440;
        const maxH = viewZoneId === 'backyard_01' ? 450 : 320;
        for (let i = osmanthusPetals.length - 1; i >= 0; i--) {
          const p = osmanthusPetals[i];
          p.age += dt;
          if (reduced) continue;
          if (p.kind === 'summer') {
            p.x += Math.sin(nowSec * 1.4 + p.phase) * 9 * dt;
            p.y += Math.cos(nowSec * 1.8 + p.phase) * 6 * dt;
          } else {
            p.x += (p.vx + Math.sin(nowSec * 2.0 + p.phase) * 6) * dt;
            p.y += p.vy * dt;
            if (p.y > maxH) {
              p.y = 48 + ((i * 17) % 36);
              p.x = 28 + ((i * 47 + Math.floor(nowSec * 9)) % maxW);
            }
          }
        }
      }
      if (viewZoneId === 'backyard_01' && backyardInfo(state).sprinkler_active && !reduced && Math.random() < Math.min(0.4, dt * 4.5)) {
        spawnParticles('hydration', 400 + (Math.random() - 0.5) * 28, 332 + (Math.random() - 0.5) * 16);
      }
      for (let i = floatingPopups.length - 1; i >= 0; i--) {
        const fp = floatingPopups[i];
        fp.age += dt;
        fp.y -= 14 * dt;
        if (fp.age >= fp.ttl) floatingPopups.splice(i, 1);
      }
    }

    function updateMovement(dt, nowSec) {
      if (!stepTo && walkQueue.length) {
        const next = walkQueue.shift();
        stepFrom = [...curTile];
        stepTo = next;
        stepProgress = 0;
        const dx = next[0] - curTile[0];
        const dy = next[1] - curTile[1];
        const direction = Math.abs(dx) >= Math.abs(dy) ? (dx >= 0 ? 'right' : 'left') : (dy >= 0 ? 'down' : 'up');
        const run = `run_${direction}`;
        walkPose = journey?.leg && map?.assets?.character_poses?.[run] ? run : `walk_${direction}`;
      }
      if (stepTo) {
        stepProgress += dt * (journey?.leg ? RUN_SPEED : WALK_SPEED);
        if (stepProgress >= 1) {
          curTile = stepTo;
          stepFrom = null;
          stepTo = null;
          stepProgress = 0;
          if (!walkQueue.length) {
            walkPose = targetPose;
          }
        }
        updateOverlayPosition();
      }
      if (!stepTo && !walkQueue.length && journey?.leg) {
        const leg = journey.leg;
        journey.leg = null;
        leg.resolve(sameTile(curTile, leg.tile) && journeyActive(journey));
      }
      for (let i = particles.length - 1; i >= 0; i--) {
        const p = particles[i];
        p.age += dt;
        p.x += p.vx * dt;
        p.y += p.vy * dt;
        if (p.age >= p.ttl) particles.splice(i, 1);
      }
      updateCatAndPetals(dt, nowSec);
    }

    function drawLayer(layer, cols, tileSize, firstRow = 0) {
      if (!Array.isArray(layer)) return;
      for (let y = firstRow; y < layer.length; y++) {
        const row = layer[y];
        for (let x = 0; x < row.length; x++) {
          const tid = row[x];
          if (tid < 0) continue;
          const sx = (tid % cols) * tileSize;
          const sy = Math.floor(tid / cols) * tileSize;
          ctx.drawImage(images.tileset, sx, sy, tileSize, tileSize, x * tileSize, y * tileSize, tileSize, tileSize);
        }
      }
    }

    function drawCharacter(nowSec) {
      const anchor = currentDrawAnchor();
      const poses = map.assets?.character_poses || {};
      const poseSpec = poses[anchor.pose] || poses.idle_down || { row: 0, cols: [0, 1, 2, 3], fps: 7 };
      const cols = poseSpec.cols || [0];
      const fps = Number(poseSpec.fps || 0);
      const frameIdx = fps > 0 ? cols[Math.floor(nowSec * fps) % cols.length] : cols[0];
      const [fw, fh] = map.assets?.character_frame_size || [48, 48];
      const [ax, ay] = map.assets?.character_anchor_px || [24, 42];
      const stepBob = !anchor.walking && fps <= 0 && (anchor.pose === 'idle_stretch' || anchor.pose === 'craving_snack')
        ? (Math.floor(nowSec * 2) % 2 === 1 ? -1 : 0)
        : 0;
      const drawX = Math.round(anchor.x - ax);
      const drawY = Math.round(anchor.y - ay) + stepBob;

      // 脚底轻阴影（睡觉/趴着看星时不额外画椭圆阴影）
      if (anchor.pose !== 'sleeping' && anchor.pose !== 'stargazing') {
        ctx.fillStyle = 'rgba(74, 49, 35, 0.22)';
        ctx.beginPath();
        ctx.ellipse(Math.round(anchor.x), Math.round(anchor.y + 1), 10, 4, 0, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.drawImage(images.character, frameIdx * fw, poseSpec.row * fh, fw, fh, drawX, drawY, fw, fh);

      // 季节与室内外轻配饰像素叠层（趴睡/躺看星等特殊卧姿自动隐藏）
      const hiddenPoses = Array.isArray(map.assets?.accessory_hidden_poses) ? map.assets.accessory_hidden_poses : ['sleeping', 'stargazing'];
      if (images.accessories && !hiddenPoses.includes(anchor.pose)) {
        const s = seasonInfo(state).season;
        const outdoor = viewZoneId === 'courtyard_01' || viewZoneId === 'rooftop_01' || viewZoneId === 'backyard_01';
        const accKey = `${s}_${outdoor ? 'outdoor' : 'indoor'}`;
        const accRow = map.assets?.accessory_rows?.[accKey];
        if (accRow !== undefined && accRow !== null) {
          const p = String(anchor.pose || '');
          const facing = (p === 'idle_up' || p === 'walk_up' || p === 'run_up' || p === 'browsing_books' || p === 'baking')
            ? 'up'
            : (p === 'idle_left' || p === 'walk_left' || p === 'run_left' || p === 'warming_hands' || p === 'peeking_telescope')
              ? 'left'
              : (p === 'idle_right' || p === 'walk_right' || p === 'run_right')
                ? 'right'
                : 'down';
          const accCol = map.assets?.accessory_columns?.[facing] ?? 0;
          const [aw, ah] = map.assets?.accessory_frame_size || [48, 48];
          ctx.drawImage(images.accessories, accCol * aw, accRow * ah, aw, ah, drawX, drawY, fw, fh);
        }
      }

      // 头顶浮动状态图标
      const fxName = anchor.walking ? '' : (POSE_FX[anchor.pose] || (state.stats?.satiety < 35 || state.stats?.hydration < 35 ? 'confused' : ''));
      const fxCell = fxName && map.assets?.icon_cells?.[fxName];
      if (fxCell && images.icons) {
        const bob = prefersReducedMotion() ? 0 : Math.round(Math.sin(nowSec * 3.2) * 2);
        ctx.drawImage(images.icons, fxCell.col * 24, fxCell.row * 24, 24, 24, Math.round(anchor.x - 8), drawY - 12 + bob, 16, 16);
      }
    }

    function drawCatNpc(nowSec) {
      const spec = map?.npcs?.cat;
      if (!spec || !images?.cat) return;
      const poses = spec.poses || {};
      const poseSpec = poses[catNpc.pose] || poses.rolling || poses.idle || { row: 0, cols: [0, 1, 2, 3], fps: 5 };
      const cols = poseSpec.cols || [0];
      const fps = Number(poseSpec.fps || 0);
      const frameIdx = fps > 0 ? cols[Math.floor(nowSec * fps) % cols.length] : cols[0];
      const [fw, fh] = spec.frame_size || [32, 32];
      const [ax, ay] = spec.anchor_px || [16, 26];
      const drawX = Math.round(catNpc.px - ax);
      const drawY = Math.round(catNpc.py - ay);

      ctx.fillStyle = 'rgba(56, 78, 38, 0.24)';
      ctx.beginPath();
      ctx.ellipse(Math.round(catNpc.px), Math.round(catNpc.py), 9, 3.5, 0, 0, Math.PI * 2);
      ctx.fill();
      ctx.drawImage(images.cat, frameIdx * fw, poseSpec.row * fh, fw, fh, drawX, drawY, fw, fh);

      if (hoveredTarget?.kind === 'cat') {
        ctx.save();
        ctx.strokeStyle = 'rgba(255, 224, 102, 0.92)';
        ctx.lineWidth = 2;
        ctx.strokeRect(drawX + 1, drawY + 1, fw - 2, fh - 2);
        ctx.restore();
      }
      if (catNpc.pose === 'happy' && images.icons) {
        const cell = map.assets?.icon_cells?.cat_paw || map.assets?.icon_cells?.heart;
        if (cell) {
          ctx.drawImage(images.icons, cell.col * 24, cell.row * 24, 24, 24, Math.round(catNpc.px - 7), drawY - 12, 14, 14);
        }
      }
    }

    function drawBackyardPlots(seasonNow, nowSec) {
      if (viewZoneId !== 'backyard_01' || !Array.isArray(map?.farm_plots) || !images?.props) return;
      const cropSprites = map.assets?.crop_sprites;
      if (!cropSprites) return;
      const groundMap = cropSprites.ground_seasons?.[seasonNow] || cropSprites.ground || {};
      const statePlots = backyardInfo(state).plots || [];
      for (const fp of map.farm_plots) {
        const srv = statePlots.find(p => p.slot_id === fp.slot_id) || {};
        const [dx, dy, pw, ph] = fp.dest_px;
        const gRect = !srv.unlocked ? groundMap.untilled : srv.watered ? groundMap.watered : groundMap.tilled;
        if (gRect) {
          ctx.drawImage(images.props, gRect[0], gRect[1], gRect[2], gRect[3], dx, dy, pw, ph);
        }
        if (srv.unlocked && srv.crop_id && Array.isArray(cropSprites[srv.crop_id])) {
          const stIdx = Math.max(0, Math.min(3, Number(srv.stage || 0)));
          const cRect = cropSprites.crop_seasons?.[seasonNow]?.[srv.crop_id] || cropSprites[srv.crop_id][stIdx];
          if (cRect) {
            ctx.drawImage(images.props, cRect[0], cRect[1], cRect[2], cRect[3], dx, dy, pw, ph);
          }
          if (stIdx >= 3 && images.icons && map.assets?.icon_cells?.star) {
            const sc = map.assets.icon_cells.star;
            const bob = prefersReducedMotion() ? 0 : Math.round(Math.sin(nowSec * 4 + fp.slot_id) * 1.5);
            ctx.drawImage(images.icons, sc.col * 24, sc.row * 24, 24, 24, dx + pw - 14, dy - 4 + bob, 12, 12);
          }
        }
        if (hoveredTarget?.kind === 'farm_plot' && hoveredTarget.slotId === fp.slot_id) {
          ctx.save();
          ctx.strokeStyle = 'rgba(255, 224, 102, 0.94)';
          ctx.lineWidth = 2;
          ctx.strokeRect(dx + 1, dy + 1, pw - 2, ph - 2);
          ctx.restore();
        }
      }
    }

    function drawCanvasIcon(key, x, y, size) {
      const cell = map.assets?.icon_cells?.[key];
      if (cell && images.icons) {
        ctx.drawImage(images.icons, cell.col * 24, cell.row * 24, 24, 24, x, y, size, size);
      }
    }

    function drawMoon(x, y, size, opacity = 1) {
      const atlas = map.assets?.moon;
      if (!images.moon || !atlas) return;
      const { frame_size: frameSize, cols } = atlas;
      const frameCount = cols * cols;
      const frame = Math.round(moonInfo(state).cycle_fraction * frameCount) % frameCount;
      if (!frame) return;
      ctx.save();
      ctx.globalAlpha *= opacity;
      ctx.drawImage(images.moon, frame % cols * frameSize, Math.floor(frame / cols) * frameSize,
        frameSize, frameSize, x, y, size, size);
      ctx.restore();
    }

    function drawCourtyardNightSky(rect, nowSec) {
      const [x, y, width, height] = rect;
      const weather = weatherInfo(state);
      const season = seasonInfo(state).season;
      const clear = !weather.enabled || weather.condition === 'sunny' || weather.condition === 'partly_cloudy';
      const seasonX = Number(map.assets?.night_sky_season_x?.[season] || 0);
      ctx.drawImage(images.nightSky, seasonX, clear ? 0 : height, width, height, x, y, width, height);
      if (!clear) return;
      const cloudy = weather.enabled && weather.condition === 'partly_cloudy';
      drawMoon(x + width - 116, y + 5, 56, cloudy ? 0.8 : 1);
      if (!prefersReducedMotion()) {
        const glow = 0.38 + 0.22 * Math.sin(nowSec * 1.5);
        ctx.fillStyle = `rgba(255, 243, 200, ${glow})`;
        for (const [sx, sy] of [[48, 24], [160, 18], [486, 18], [582, 16], [608, 54]]) {
          ctx.fillRect(x + sx, y + sy, 2, 2);
        }
      }
    }

    function drawSkyPattern(rect, nowSec, opts = {}) {
      const [px, py, pw, ph] = rect;
      const w = weatherInfo(state);
      const phase = state.lighting_phase || 'afternoon';
      const season = seasonInfo(state).season;
      const night = isNight(phase);
      const cond = w.enabled ? (w.condition || 'sunny') : 'sunny';
      const reduced = prefersReducedMotion();
      const sunnyDaySky = { spring: '#A4DDF8', summer: '#7EC8F2', autumn: '#97C9EA', winter: '#C5DCF0' }[season] || '#9AD6F5';
      const skyColor = night
        ? (cond === 'sunny' || cond === 'partly_cloudy' ? '#172042' : '#22283A')
        : cond === 'sunny'
          ? (phase === 'evening' ? (season === 'winter' ? '#DFAC96' : '#F3AD72') : sunnyDaySky)
          : cond === 'partly_cloudy'
            ? (phase === 'evening' ? '#E4A882' : '#96C3DE')
            : cond === 'snowy'
              ? '#BDD3E6'
              : (cond === 'rainy' || cond === 'stormy' ? '#5E728D' : '#95A5B8');

      ctx.fillStyle = skyColor;
      ctx.fillRect(px, py, pw, ph);
      if (opts.viewRect && images?.props) {
        ctx.drawImage(images.props, ...opts.viewRect,
          px, py + ph - opts.viewHeight, pw, opts.viewHeight);
      }

      const tSec = reduced ? 0 : nowSec;
      if (night && (cond === 'sunny' || cond === 'partly_cloudy')) {
        const count = opts.starsCount || Math.max(4, Math.floor((pw * ph) / 140));
        for (let i = 0; i < count; i++) {
          const sx = px + 3 + ((i * 37 + 11) % Math.max(4, pw - 6));
          const sy = py + 3 + ((i * 23 + 7) % Math.max(4, ph - 6));
          const twinkle = (Math.floor(tSec * 2.2 + i) % 3) !== 0;
          ctx.fillStyle = twinkle ? '#FFE885' : '#A9BCEB';
          ctx.fillRect(sx, sy, (i % 5 === 0) ? 2 : 1, 1);
        }
        if (opts.showMoon) {
          const moonSize = Math.min(40, pw - 6, ph - 4);
          if (moonSize >= 10) drawMoon(px + 3, py + 2, moonSize);
        }
        if (opts.showMoon && !reduced && pw >= 42) {
          const cycle = nowSec % 9;
          if (cycle < 1.1) {
            const p = cycle / 1.1;
            const mx = Math.round(px + 14 + p * (pw - 26));
            const my = Math.round(py + 6 + p * Math.min(20, ph - 12));
            ctx.fillStyle = '#FFF8D6';
            ctx.fillRect(mx, my, 4, 1);
            ctx.fillRect(mx - 3, my - 1, 3, 1);
          }
        }
      }

      if (cond === 'sunny' && !night) {
        if (opts.showSun && pw >= 80) {
          ctx.fillStyle = 'rgba(255, 240, 168, 0.9)';
          ctx.fillRect(px + pw - 42, py + 12, 16, 16);
          ctx.fillStyle = 'rgba(255, 247, 204, 0.35)';
          ctx.fillRect(px + pw - 46, py + 8, 24, 24);
        } else if (!opts.viewRect) {
          ctx.fillStyle = 'rgba(255, 240, 170, 0.36)';
          ctx.fillRect(px + 2, py + 2, Math.max(4, Math.floor(pw / 4)), Math.max(4, Math.floor(ph / 6)));
          ctx.fillRect(px + 2, py + 6, Math.max(6, pw - 8), Math.max(6, ph - 10));
        }
      }
      if (cond === 'partly_cloudy' || cond === 'cloudy' || cond === 'foggy' || (opts.showSun && cond === 'sunny' && !night)) {
        ctx.fillStyle = cond === 'cloudy' ? 'rgba(218, 226, 236, 0.72)' : 'rgba(255, 250, 242, 0.80)';
        const cloudCount = Math.max(1, Math.floor(pw / 90));
        for (let c = 0; c < cloudCount; c++) {
          const cw = Math.min(28, Math.max(8, Math.floor(pw / 6)));
          const shift = Math.floor((tSec * 4 + c * 47) % Math.max(4, pw - cw));
          const cx = px + 2 + shift;
          const cy = py + 8 + ((c * 13) % Math.max(8, ph - 16));
          ctx.fillRect(cx, cy, cw, 5);
          ctx.fillRect(cx + 3, cy - 2, Math.max(4, cw - 6), 3);
        }
      } else if (cond === 'rainy' || cond === 'stormy') {
        if (cond === 'stormy' && !reduced && Math.floor(nowSec * 4) % 19 === 0) {
          ctx.fillStyle = 'rgba(235, 244, 255, 0.72)';
          ctx.fillRect(px, py, pw, ph);
        }
        ctx.fillStyle = cond === 'stormy' ? '#B9D6F2' : '#CBE4FA';
        const drops = Math.max(4, Math.floor(pw / 10));
        for (let i = 0; i < drops; i++) {
          const rx = px + ((i * 11 + Math.floor(tSec * 6)) % Math.max(2, pw - 2));
          const ry = py + ((i * 9 + Math.floor(tSec * 28)) % Math.max(4, ph - 4));
          ctx.fillRect(rx, ry, 1, 4);
        }
      } else if (cond === 'snowy') {
        ctx.fillStyle = '#FFFFFF';
        const flakes = Math.max(4, Math.floor(pw / 12));
        for (let i = 0; i < flakes; i++) {
          const sway = Math.round(Math.sin(tSec * 2 + i) * 2);
          const sx = px + Math.max(0, Math.min(pw - 2, ((i * 13 + 3 + sway) % Math.max(3, pw))));
          const sy = py + ((i * 8 + Math.floor(tSec * 10)) % Math.max(3, ph - 2));
          ctx.fillRect(sx, sy, 2, 2);
        }
      }
    }

    function drawWindowWeather(nowSec) {
      const cutouts = map?.cutouts;
      if (!cutouts) return;
      const view = cutouts.window_view;
      const phase = state.lighting_phase || 'afternoon';
      const night = isNight(phase);
      const weather = weatherInfo(state);
      const condition = weather.enabled ? (weather.condition || 'sunny') : 'sunny';
      const season = seasonInfo(state).season;
      const dayView = condition === 'snowy' ? view?.day_rects?.winter : view?.day_rects?.[season];
      const landscape = night ? view?.night_rect
        : ['sunny', 'partly_cloudy', 'snowy'].includes(condition) ? dayView
          : view?.overcast_rect || dayView;
      for (const [panes, skylight] of [[cutouts.window_panes, false], [cutouts.skylight_panes, true]]) {
        if (!Array.isArray(panes)) continue;
        const totalWidth = panes.reduce((width, pane) => width + pane[2], 0);
        let left = 0;
        for (const [index, pane] of panes.entries()) {
          const [x, y, width, height] = pane;
          const opts = { showMoon: skylight && index === 0, showSun: skylight && index === 1,
            starsCount: skylight ? 8 : 4 };
          if (landscape) {
            const [sx, sy, sw, sh] = landscape;
            const x0 = Math.round(sw * left / totalWidth);
            const x1 = Math.round(sw * (left + width) / totalWidth);
            opts.viewRect = [sx + x0, sy, x1 - x0, sh];
            opts.viewHeight = Math.min(height, view.height_px);
          }
          left += width;
          drawSkyPattern(pane, nowSec, opts);
          if (opts.viewRect) {
            ctx.fillStyle = night ? 'rgba(252, 227, 189, 0.13)' : 'rgba(255, 251, 224, 0.27)';
            const length = Math.min(10, width - 5, height - 5);
            const startX = x + Math.floor(width * 0.68);
            for (let step = 0; step < length; step++) {
              ctx.fillRect(startX - step, y + 3 + step, 2, 1);
            }
            ctx.fillStyle = night ? 'rgba(252, 227, 189, 0.07)' : 'rgba(255, 251, 224, 0.16)';
            ctx.fillRect(x + 2, y + 3, 1, Math.min(15, height - 4));
          }
        }
      }
    }

    function drawRoomSunbeams() {
      for (const [x, y, width, height] of map.cutouts?.window_panes || []) {
        const startY = y + height;
        const endY = startY + 56;
        const light = ctx.createLinearGradient(0, startY, 0, endY);
        light.addColorStop(0, 'rgba(255, 239, 189, 0.22)');
        light.addColorStop(1, 'rgba(255, 239, 189, 0)');
        ctx.fillStyle = light;
        ctx.beginPath();
        ctx.moveTo(x, startY);
        ctx.lineTo(x + width, startY);
        ctx.lineTo(x + width + 28, endY);
        ctx.lineTo(x + 14, endY);
        ctx.closePath();
        ctx.fill();
      }
    }

    function drawLighting(nowSec) {
      const phase = state.lighting_phase || 'afternoon';
      const season = seasonInfo(state).season;
      const feat = state.features || {};
      const w = weatherInfo(state);
      const { w: cw, h: ch } = canvasDims();
      const rainyRoom = w.enabled && (w.condition === 'rainy' || w.condition === 'stormy');
      const lampOn2F = feat.lamp_2f_on !== false;
      if (phase === 'morning') {
        ctx.fillStyle = rainyRoom ? 'rgba(130, 154, 184, 0.14)' : (season === 'spring' ? 'rgba(255, 236, 242, 0.08)' : 'rgba(255, 248, 220, 0.08)');
        ctx.fillRect(0, 0, cw, ch);
      } else if (phase === 'afternoon') {
        if (rainyRoom) {
          ctx.fillStyle = 'rgba(110, 138, 175, 0.12)';
          ctx.fillRect(0, 0, cw, ch);
        } else if ((w.enabled && w.condition === 'snowy') || season === 'winter') {
          ctx.fillStyle = 'rgba(210, 232, 250, 0.09)';
          ctx.fillRect(0, 0, cw, ch);
        } else if (season === 'autumn') {
          ctx.fillStyle = 'rgba(255, 214, 156, 0.08)';
          ctx.fillRect(0, 0, cw, ch);
        }
        if (!rainyRoom && w.enabled && w.condition === 'sunny' && viewZoneId === 'room_home_01') {
          drawRoomSunbeams();
        }
      } else if (phase === 'evening') {
        ctx.fillStyle = rainyRoom ? 'rgba(84, 96, 136, 0.18)' : 'rgba(255, 148, 66, 0.16)';
        ctx.fillRect(0, 0, cw, ch);
      } else if (phase === 'night') {
        ctx.fillStyle = viewZoneId === 'room_2f_01' && !lampOn2F ? 'rgba(18, 16, 46, 0.42)' : 'rgba(28, 22, 56, 0.28)';
        ctx.fillRect(0, 0, cw, ch);
      } else if (phase === 'late_night') {
        ctx.fillStyle = viewZoneId === 'room_2f_01' && !lampOn2F ? 'rgba(10, 10, 32, 0.56)' : 'rgba(14, 14, 38, 0.48)';
        ctx.fillRect(0, 0, cw, ch);
      }

      for (const light of map.lights || []) {
        if (viewZoneId === 'room_2f_01' && light.id === 'night_lamp' && !lampOn2F) continue;
        if (!Array.isArray(light.phases) || !light.phases.includes(phase)) continue;
        const pulse = prefersReducedMotion() ? 1 : (1 + Math.sin(nowSec * 2 + light.x) * 0.04);
        const isRoomWindow = viewZoneId === 'room_home_01' && light.id === 'window_light';
        const r = (light.radius || 80) * pulse * (isRoomWindow ? 0.7 : 1);
        const grad = ctx.createRadialGradient(light.x, light.y, 4, light.x, light.y, r);
        grad.addColorStop(0, light.color || 'rgba(255, 224, 160, 0.35)');
        grad.addColorStop(1, 'rgba(255, 224, 160, 0)');
        ctx.save();
        ctx.globalCompositeOperation = 'lighter';
        if (isRoomWindow) ctx.globalAlpha = 0.38;
        ctx.fillStyle = grad;
        ctx.beginPath();
        ctx.arc(light.x, light.y, r, 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();
      }

      if (viewZoneId === 'room_2f_01' && lampOn2F && ['evening', 'night', 'late_night'].includes(phase)) {
        const grad = ctx.createRadialGradient(48, 144, 4, 48, 144, 92);
        grad.addColorStop(0, 'rgba(255, 220, 140, 0.44)');
        grad.addColorStop(1, 'rgba(255, 220, 140, 0)');
        ctx.save();
        ctx.globalCompositeOperation = 'lighter';
        ctx.fillStyle = grad;
        ctx.beginPath();
        ctx.arc(48, 144, 92, 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();
      }

      if (viewZoneId === 'room_home_01' && season === 'winter' && feat.brazier_1f_on !== false) {
        const pulse = prefersReducedMotion() ? 1 : (1 + Math.sin(nowSec * 3.1) * 0.06);
        const rad = 76 * pulse;
        const grad = ctx.createRadialGradient(80, 208, 4, 80, 208, rad);
        grad.addColorStop(0, 'rgba(255, 166, 86, 0.36)');
        grad.addColorStop(1, 'rgba(255, 140, 64, 0)');
        ctx.save();
        ctx.globalCompositeOperation = 'lighter';
        ctx.fillStyle = grad;
        ctx.beginPath();
        ctx.arc(80, 208, rad, 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();
      }

      if (viewZoneId === 'courtyard_01' && ['evening', 'night', 'late_night'].includes(phase)) {
        for (const [wx, wy, ww, wh] of map.cutouts?.night_windows || []) {
          const cx = wx + ww / 2;
          const cy = wy + wh / 2;
          const rad = Math.max(ww, wh) * 1.05;
          const grad = ctx.createRadialGradient(cx, cy, 2, cx, cy, rad);
          grad.addColorStop(0, phase === 'evening' ? 'rgba(255, 228, 135, 0.16)' : 'rgba(255, 226, 128, 0.22)');
          grad.addColorStop(1, 'rgba(255, 200, 96, 0)');
          ctx.save();
          ctx.globalCompositeOperation = 'lighter';
          ctx.fillStyle = grad;
          ctx.beginPath();
          ctx.arc(cx, cy, rad, 0, Math.PI * 2);
          ctx.fill();
          ctx.restore();
        }
      }
    }

    let previewClockMinute;
    function drawFrame(tsMs) {
      if (!shown || !active || document.hidden || !root?.isConnected) {
        rafId = 0;
        return;
      }
      const dt = lastFrameMs ? Math.min(0.1, (tsMs - lastFrameMs) / 1000) : 0.016;
      lastFrameMs = tsMs;
      const nowSec = tsMs / 1000;

      if (state._fallback) {
        const minute = Math.floor(Date.now() / 60000);
        if (minute !== previewClockMinute) {
          previewClockMinute = minute;
          const beijing = beijingNow();
          state.beijing_time = beijing.text;
          state.lighting_phase = beijing.phase;
          syncDerivedFeaturesFromWeather();
          renderHud();
        }
      }
      updateMovement(dt, nowSec);

      if (map && images) {
        ctx.imageSmoothingEnabled = false;
        const { w: cw, h: chPx, T } = canvasDims();
        ctx.clearRect(0, 0, cw, chPx);
        const cols = map.assets?.tileset_cols || 8;

        // 屋顶露台开放天空先于地板瓦片绘制
        if (Array.isArray(map.cutouts?.sky_rect)) {
          drawSkyPattern(map.cutouts.sky_rect, nowSec, { showMoon: true, showSun: true, starsCount: 28 });
        }

        const nightSkyRect = isNight(state.lighting_phase) && images.nightSky ? map.cutouts?.night_sky : null;
        if (nightSkyRect) drawCourtyardNightSky(nightSkyRect, nowSec);
        const seasonNow = seasonInfo(state).season;
        const seasonLayers = map.season_layers?.[seasonNow];
        drawLayer(seasonLayers?.floor || map.layers?.floor, cols, T, nightSkyRect ? (nightSkyRect[1] + nightSkyRect[3]) / T : 0);
        drawLayer(seasonLayers?.walls || map.layers?.walls, cols, T);
        drawWindowWeather(nowSec);
        if (viewZoneId === 'backyard_01') {
          drawBackyardPlots(seasonNow, nowSec);
        }

        // Y-Sort 家具、城建地块、物流小人、小猫与星糖深度排序绘制
        const visibleProps = (map.props || []).filter(isPropVisible);
        const drawList = visibleProps.map(p => ({
          kind: 'prop',
          sortY: (p.sort_y || 0) + (p.overlay ? 0.5 : 0),
          prop: p,
        }));
        if (viewZoneId === currentCharZone()) {
          const ch = currentDrawAnchor();
          drawList.push({ kind: 'character', sortY: ch.sortY });
        }
        if (viewZoneId === 'courtyard_01' && map.npcs?.cat && images.cat) {
          drawList.push({ kind: 'cat', sortY: catNpc.py });
        }
        drawList.sort((a, b) => a.sortY - b.sortY);

        for (const item of drawList) {
          if (item.kind === 'character') {
            drawCharacter(nowSec);
          } else if (item.kind === 'cat') {
            drawCatNpc(nowSec);
          } else {
            const p = item.prop;
            const [sx, sy, w, h] = resolvePropSrcRect(p, nowSec);
            const [dx, dy] = p.dest_px;
            ctx.drawImage(images.props, sx, sy, w, h, dx, dy, w, h);
            if (map.slots) drawPropDecor(p, state);

            if (p.prop_id === 'house_exterior' && ['evening', 'night', 'late_night'].includes(state.lighting_phase)) {
              const alpha = state.lighting_phase === 'evening' ? 0.35 : 0.53;
              for (const [wx, wy, ww, wh] of map.cutouts?.night_windows || []) {
                ctx.fillStyle = `rgba(255, 212, 92, ${alpha})`;
                ctx.fillRect(wx, wy, ww, wh);
                ctx.fillStyle = `rgba(255, 248, 198, ${alpha * 0.6})`;
                ctx.fillRect(wx + 2, wy + 2, Math.max(2, ww - 4), Math.max(2, wh - 4));
              }
            }
            if (p.prop_id === 'kitchen_oven' && state.features?.oven?.item && !prefersReducedMotion()) {
              ctx.fillStyle = 'rgba(255, 245, 224, 0.72)';
              for (let s = 0; s < 3; s++) {
                const rise = ((nowSec * 12 + s * 6) % 14);
                ctx.fillRect(dx + 22 + s * 8, Math.round(dy + 12 - rise), 2, 2);
              }
            }
            if (hoveredTarget?.kind === 'prop' && hoveredTarget.prop.prop_id === p.prop_id) {
              ctx.save();
              ctx.strokeStyle = 'rgba(255, 224, 102, 0.92)';
              ctx.lineWidth = 2;
              ctx.strokeRect(dx + 1, dy + 1, w - 2, h - 2);
              ctx.restore();
            }
          }
        }

        if (journey?.leg && viewZoneId === currentCharZone()) {
          const [x, y] = journey.leg.tile;
          ctx.save();
          ctx.strokeStyle = '#E8B85B';
          ctx.lineWidth = 2;
          ctx.strokeRect(x * T + 3, y * T + 3, T - 6, T - 6);
          ctx.restore();
        }

        if (viewZoneId === 'courtyard_01' || viewZoneId === 'rooftop_01' || viewZoneId === 'backyard_01') {
          const nightOutdoor = isNight(state.lighting_phase) || state.lighting_phase === 'evening';
          for (let i = 0; i < osmanthusPetals.length; i++) {
            const p = osmanthusPetals[i];
            if (p.kind === 'summer' && !p.burst && !nightOutdoor) continue;
            const px = Math.round(p.x);
            const py = Math.round(p.y);
            if (p.kind === 'spring') {
              ctx.fillStyle = i % 2 === 0 ? '#F9C3D2' : '#FFE8F0';
              ctx.fillRect(px, py, 2, 2);
            } else if (p.kind === 'summer') {
              const pulse = prefersReducedMotion() ? 0.85 : (0.55 + 0.4 * Math.sin(nowSec * 3.0 + p.phase));
              ctx.fillStyle = `rgba(225, 250, 128, ${pulse.toFixed(2)})`;
              ctx.fillRect(px, py, 2, 2);
            } else if (p.kind === 'winter') {
              ctx.fillStyle = i % 3 === 0 ? '#FFFFFF' : '#DDEEFF';
              ctx.fillRect(px, py, i % 4 === 0 ? 2 : 1, i % 4 === 0 ? 2 : 1);
            } else if (p.kind === 'leaf') {
              ctx.fillStyle = i % 2 === 0 ? '#DA6133' : '#E8963A';
              ctx.fillRect(px, py, 2, 2);
            } else {
              ctx.fillStyle = p.burst ? '#FFE270' : '#F4C542';
              ctx.fillRect(px, py, 2, 2);
            }
          }
        }

        if (hoveredTarget?.kind === 'portal') {
          const [rx, ry, rw, rh] = portalHitBox(hoveredTarget.portal, T);
          ctx.save();
          ctx.strokeStyle = 'rgba(255, 224, 102, 0.92)';
          ctx.lineWidth = 2;
          ctx.strokeRect(rx + 1, ry + 1, rw - 2, rh - 2);
          ctx.restore();
        }

        drawLighting(nowSec);

        // 桌面未读便利贴跳动角标（照常亮于夜灯层上方，点击即开便签箱）
        const noteBadge = unreadNoteTarget();
        const noteCell = noteBadge && map.assets?.icon_cells?.note_unread;
        if (noteBadge && noteCell && images.icons) {
          const bob = prefersReducedMotion() ? 0 : Math.round(Math.sin(nowSec * 3.5) * 1.5);
          const drawNy = noteBadge.y + bob;
          if (hoveredTarget?.kind === 'note_badge') {
            ctx.save();
            ctx.strokeStyle = 'rgba(255, 224, 102, 0.95)';
            ctx.lineWidth = 2;
            ctx.strokeRect(noteBadge.x - 1, drawNy - 1, 26, 26);
            ctx.restore();
          }
          ctx.drawImage(images.icons, noteCell.col * 24, noteCell.row * 24, 24, 24, noteBadge.x, drawNy, 24, 24);
        }


        // 点击互动与物流收益浮动跳字特效
        if (typeof ctx.fillText === 'function' && floatingPopups.length) {
          ctx.save();
          ctx.font = 'bold 11px sans-serif';
          for (const fp of floatingPopups) {
            ctx.globalAlpha = Math.max(0, 1 - fp.age / fp.ttl);
            ctx.fillStyle = '#231B2E';
            ctx.fillText(fp.text, Math.round(fp.x - 16) + 1, Math.round(fp.y) + 1);
            ctx.fillStyle = fp.color || '#ffe082';
            ctx.fillText(fp.text, Math.round(fp.x - 16), Math.round(fp.y));
          }
          ctx.restore();
        }
        if (images.icons) {
          for (const p of particles) {
            const cell = map.assets?.icon_cells?.[p.kind];
            if (!cell) continue;
            ctx.save();
            ctx.globalAlpha = Math.max(0, 1 - p.age / p.ttl);
            ctx.drawImage(images.icons, cell.col * 24, cell.row * 24, 24, 24, Math.round(p.x - 8), Math.round(p.y - 8), 16, 16);
            ctx.restore();
          }
        }
      }

      rafId = requestAnimationFrame(drawFrame);
    }

    function startLoop() {
      if (!rafId && shown && active && !document.hidden) {
        lastFrameMs = 0;
        rafId = requestAnimationFrame(drawFrame);
      }
    }

    function stopLoop() {
      if (rafId) {
        cancelAnimationFrame(rafId);
        rafId = 0;
      }
    }

    function schedulePoll() {
      clearTimeout(pollTimer);
      if (!shown || !active || !board?.isConnected || document.hidden || isMockMode()) return;
      pollTimer = setTimeout(async () => {
        if (!board?.isConnected) return;
        await refreshState();
        schedulePoll();
      }, POLL_MS);
    }

    function stopPoll() {
      clearTimeout(pollTimer);
      pollTimer = null;
    }

    function syncLifecycle() {
      if (root) root.hidden = !shown;
      if (shown && active && !document.hidden) {
        fitBoard();
        startLoop();
        if (!isMockMode() && Date.now() - lastFetchAt > 4000) void refreshState();
        schedulePoll();
      } else {
        cancelJourney(false);
        stopLoop();
        stopPoll();
      }
    }

    async function loadAssets() {
      if (map && images) return;
      await ensureZoneAssets(viewZoneId, { snapToTile: true });
    }

    document.addEventListener('visibilitychange', () => {
      syncLifecycle();
    });

    return {
      mount(container) {
        host = container;
        if (!root) buildDom();
        if (root.parentNode !== host) host.append(root);
        syncLifecycle();
        renderHud();
        void loadAssets().then(() => {
          fitBoard();
          syncLifecycle();
        }).catch(err => {
          dockStatus.textContent = err.message;
        });
      },
      setShown(v) {
        shown = Boolean(v);
        syncLifecycle();
      },
      setActive(v) {
        active = Boolean(v);
        syncLifecycle();
      },
      setVisible(v) {
        active = Boolean(v);
        syncLifecycle();
      },
      worldGroup: currentGroupId,
      playWorldSfx: playSfx,
      fitStage: fitBoard,
      interactionMode: () => interactionMode,
      refresh() {
        if (!root) return;
        if (shown && active && !isMockMode()) return refreshState();
        renderHud();
      },
      destroy() {
        cancelJourney(false);
        stopLoop();
        stopPoll();
        clearTimeout(toastTimer);
        resizeObs?.disconnect();
      },
    };
  }

  window.TulpaWorldStage = createWorldStage();
})();
