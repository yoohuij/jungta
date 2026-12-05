import asyncio
import logging
from contextlib import closing

import discord
from discord import app_commands


LOG = logging.getLogger(__name__)
AFFILIATIONS = {'peak': '정점', 'heaven': '천상', 'jaegyeom': '재겸', 'light': '빛팸', 'white': '백강'}
ROLE_KEYS = ('family_role', *(f'{key}_role' for key in AFFILIATIONS))


class Verification:
    def __init__(self, bot, panel_feature):
        self.bot, self.panel_feature = bot, panel_feature
        self.database = panel_feature.ns['database']
        self.locks = {}

    def settings(self, guild_id):
        with closing(self.database()) as db:
            cursor = db.execute('SELECT * FROM verification_settings WHERE guild_id=?', (guild_id,))
            row = cursor.fetchone()
            return dict(zip([c[0] for c in cursor.description], row)) if row else {}

    def allowed(self, interaction):
        return interaction.guild is not None and not interaction.user.bot and not self.panel_feature.ns['is_suspended'](interaction.user.id)

    def check(self, member, config, transfer):
        if not all(config.get(key) for key in ROLE_KEYS):
            raise ValueError('관리자가 설정패널에서 기본멤버와 소속 역할 5개를 먼저 지정해야 합니다.')
        if len({config[key] for key in ROLE_KEYS}) != len(ROLE_KEYS):
            raise ValueError('기본멤버와 소속 역할은 서로 다르게 설정해야 합니다.')
        held = {role.id for role in member.roles}
        affiliations = {config[f'{key}_role'] for key in AFFILIATIONS}
        if transfer and config['family_role'] not in held:
            raise ValueError('기본멤버 역할이 없습니다. 먼저 /인증을 진행해 주세요.')
        if not transfer and held & affiliations:
            raise ValueError('이미 소속 역할이 있습니다. /소속이전으로 변경해 주세요.')

    async def complete(self, interaction, choice, transfer=False):
        if choice not in AFFILIATIONS or not self.allowed(interaction):
            raise ValueError('현재 소속 인증을 사용할 수 없습니다.')
        guild = interaction.guild
        async with self.locks.setdefault((guild.id, interaction.user.id), asyncio.Lock()):
            config = self.settings(guild.id)
            member = await guild.fetch_member(interaction.user.id)
            self.check(member, config, transfer)
            roles = {role.id: role for role in await guild.fetch_roles()}
            me = await guild.fetch_member(self.bot.user.id)
            if not me.guild_permissions.manage_roles:
                raise ValueError('봇의 역할 관리 권한이 필요합니다.')
            held = {role.id for role in member.roles}
            selected = config[f'{choice}_role']
            old = {config[f'{key}_role'] for key in AFFILIATIONS} & held - {selected}
            additions = {selected} - held
            if not transfer:
                additions |= {config['family_role']} - held
            for rid in additions | old:
                role = roles.get(rid)
                if role is None or role.is_default() or role.managed or role >= me.top_role:
                    raise ValueError('봇이 해당 역할을 관리할 수 없습니다. 역할 순서와 설정을 확인해 주세요.')
            if not self.allowed(interaction) or config != self.settings(guild.id):
                raise ValueError('설정이 변경됐습니다. 다시 시도해 주세요.')
            if additions:
                await member.add_roles(*(roles[rid] for rid in additions), reason='소속 인증 또는 이전', atomic=True)
            if old:
                await member.remove_roles(*(roles[rid] for rid in old), reason='소속이전: 이전 소속 해제', atomic=True)
            return f'{AFFILIATIONS[choice]} 소속으로 이전했습니다. 기본멤버는 유지됩니다.' if transfer else f'인증 완료. 기본멤버와 {AFFILIATIONS[choice]} 소속 역할을 부여했습니다.'


class VerificationPanel(discord.ui.View):
    def __init__(self, feature, interaction, transfer=False):
        super().__init__(timeout=600)
        self.feature, self.transfer = feature, transfer
        self.user_id, self.guild_id = interaction.user.id, interaction.guild_id
        self.choice = None
        self.closed = False
        self.lock = asyncio.Lock()
        self.message = None
        self.select = discord.ui.Select(placeholder='소속을 선택하세요', options=[discord.SelectOption(label=label, value=key) for key, label in AFFILIATIONS.items()])
        self.select.callback = self.choose
        self.add_item(self.select)
        self.send_button = discord.ui.Button(label='전송', style=discord.ButtonStyle.primary, disabled=True)
        self.send_button.callback = self.submit
        self.add_item(self.send_button)
        cancel = discord.ui.Button(label='취소')
        cancel.callback = self.cancel
        self.add_item(cancel)

    async def interaction_check(self, interaction):
        if self.closed or interaction.user.id != self.user_id or interaction.guild_id != self.guild_id or not self.feature.allowed(interaction):
            await interaction.response.send_message('본인의 사용 가능한 패널만 조작할 수 있습니다.', ephemeral=True)
            return False
        return True

    async def choose(self, interaction):
        async with self.lock:
            if not await self.interaction_check(interaction):
                return
            self.choice = self.select.values[0]
            for option in self.select.options:
                option.default = option.value == self.choice
            self.send_button.disabled = False
            await interaction.response.edit_message(view=self)

    async def submit(self, interaction):
        async with self.lock:
            if not await self.interaction_check(interaction):
                return
            await interaction.response.defer(ephemeral=True)
            try:
                async with asyncio.timeout(120):
                    result = await self.feature.complete(interaction, self.choice, self.transfer)
            except ValueError as exc:
                await interaction.edit_original_response(content=str(exc), view=self)
                return
            except (discord.HTTPException, TimeoutError):
                LOG.exception('소속 역할 처리 실패')
                await interaction.edit_original_response(content='역할 처리를 완료하지 못했습니다. 일부 역할이 적용됐을 수 있습니다. 관리자가 권한을 확인한 뒤 /소속이전으로 다시 시도해 주세요.', view=self)
                return
            self.closed = True
            self.stop()
            await interaction.edit_original_response(content=result, view=None, allowed_mentions=discord.AllowedMentions.none())

    async def cancel(self, interaction):
        async with self.lock:
            if not await self.interaction_check(interaction):
                return
            self.closed = True
            self.stop()
            await interaction.response.edit_message(content='취소했습니다. 역할은 변경하지 않았습니다.', view=None)

    async def on_timeout(self):
        async with self.lock:
            self.closed = True
            if self.message:
                try:
                    await self.message.edit(content='시간이 만료됐습니다. 명령어를 다시 실행해 주세요.', view=None)
                except discord.HTTPException:
                    pass


def install(bot, panel_feature):
    feature = Verification(bot, panel_feature)

    async def open_panel(interaction, transfer):
        if not feature.allowed(interaction):
            await interaction.response.send_message('서버에서 본인 계정으로 사용해 주세요.', ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            member = await interaction.guild.fetch_member(interaction.user.id)
            feature.check(member, feature.settings(interaction.guild_id), transfer)
        except ValueError as exc:
            await interaction.edit_original_response(content=str(exc))
            return
        except discord.HTTPException:
            await interaction.edit_original_response(content='현재 역할을 확인하지 못했습니다. 잠시 후 다시 시도해 주세요.')
            return
        panel = VerificationPanel(feature, interaction, transfer)
        await interaction.edit_original_response(content='소속을 선택하고 전송을 눌러 주세요.', view=panel)
        panel.message = await interaction.original_response()

    @bot.tree.command(name='인증', description='·')
    @app_commands.guild_only()
    async def verify(interaction: discord.Interaction):
        await open_panel(interaction, False)

    @bot.tree.command(name='소속이전', description='·')
    @app_commands.guild_only()
    async def transfer(interaction: discord.Interaction):
        await open_panel(interaction, True)

    return feature
