# CODE MORT (14/12/2026) — application héritée « Venus », absente de INSTALLED_APPS ; conservée commentée.
# # Venus/consumers.py
#
# from channels.generic.websocket import AsyncWebsocketConsumer
# import json
#
#
# class ChatConsumer(AsyncWebsocketConsumer):
#     async def connect(self):
#         await self.accept()
#
#     async def disconnect(self, close_code):
#         pass
#
#     async def receive(self, text_data):
#         text_data_json = json.loads(text_data)
#         message = text_data_json['message']
#
#         # Send message back to WebSocket
#         await self.send(text_data=json.dumps({
#             'message': message
#         }))
