<template>
  <div>
    <el-card>
      <template #header>
        <div style="font-size: 16px; font-weight: bold">
          <span>AI智能助手</span>
        </div>
      </template>

      <div
        ref="listRef"
        style="
          height: 480px;
          overflow-y: auto;
          padding: 8px 4px;
          background-color: #fafafa;
          border-radius: 6px;
        "
      >
        <div
          v-for="(item, index) in messages"
          :key="index"
          :style="{
            display: 'flex',
            justifyContent: item.role === 'user' ? 'flex-end' : 'flex-start',
            marginBottom: '12px',
          }"
        >
          <div
            :style="{
              maxWidth: '70%',
              padding: '10px 12px',
              borderRadius: '8px',
              backgroundColor: item.role === 'user' ? '#409eff' : '#fff',
              color: item.role === 'user' ? '#fff' : '#333',
              lineHeight: '1.6',
              boxShadow: '0 1px 2px rgba(0, 0, 0, 0.06)',
            }"
          >
            <div
              v-if="item.role === 'assistant' && item.status"
              style="margin-bottom: 6px; font-size: 12px; color: #909399"
            >
              {{ item.status }}
            </div>
            <div
              v-if="item.role === 'assistant' && item.steps?.length"
              style="
                margin-bottom: 8px;
                font-size: 12px;
                color: #909399;
                line-height: 1.5;
              "
            >
              <div v-for="(step, i) in item.steps" :key="i">· {{ step }}</div>
            </div>
            <div v-html="parseMarkdown(item.content)"></div>
            <el-button
              v-if="item.failed && index === messages.length - 1"
              :disabled="loading"
              size="small"
              @click="sendRequest(item)"
            >重试本次请求</el-button>
          </div>
        </div>
      </div>

      <div
        style="margin-top: 12px; display: flex; gap: 8px; align-items: flex-end"
      >
        <el-input
          v-model="input"
          type="textarea"
          :rows="2"
          placeholder="问问实验室怎么预约、开放时间..."
          @keydown.enter.exact.prevent="handleSend"
          @keydown.enter.shift.stop
        ></el-input>
        <el-button type="primary" @click="handleSend" :loading="loading"
          >发送</el-button
        >
      </div>
    </el-card>
  </div>
</template>

<script setup>
import { chatStreamApi } from "@/api/ai";
import { ref, reactive, nextTick } from "vue";
import { ElMessage } from "element-plus";
import { marked } from "marked";
import DOMPurify from "dompurify"; // 过滤危险的 HTML，防止 XSS 攻击

const messages = ref([
  {
    role: "assistant",
    content:
      "你好，我是实验室预约助手。可以问规则和开放实验室，也可以说「帮我预约明天下午的实验室」，确认后我会帮你提交。",
  },
]);
const input = ref("");
const loading = ref(false);
const listRef = ref();

const scrollToBottom = () => {
  nextTick(() => {
    const elem = listRef.value;
    if (elem) elem.scrollTop = elem.scrollHeight;
  });
};

const handleSend = async () => {
  const text = input.value.trim();
  if (!text || loading.value) return;
  messages.value.push({ role: "user", content: text });
  input.value = "";
  scrollToBottom();

  const history = messages.value
    .filter((item) => !item.failed && (item.role === "user" || item.role === "assistant"))
    .map(({ role, content }) => ({ role, content }));
  const assistant = reactive({
    role: "assistant",
    content: "",
    status: "正在思考…",
    steps: [],
    failed: false,
    request: { messages: history, request_id: crypto.randomUUID() },
  });
  messages.value.push(assistant);
  await sendRequest(assistant);
};

const sendRequest = async (assistant) => {
  if (loading.value) return;
  loading.value = true;
  assistant.content = "";
  assistant.steps = [];
  assistant.failed = false;
  assistant.status = "正在思考…";
  try {
    // 重试时原样复用历史和请求ID，后端预约工具可返回上一次提交结果。
    await chatStreamApi(assistant.request, (evt) => {
      if (evt.type === "status") {
        assistant.status = evt.message || "正在思考…";
      } else if (evt.type === "tool_start") {
        const label = evt.label || evt.name || "工具";
        assistant.status = `正在${label}…`;
        assistant.steps.push(`开始：${label}`);
      } else if (evt.type === "tool_end") {
        const label = evt.label || evt.name || "工具";
        assistant.status = `${label}完成`;
        assistant.steps.push(`完成：${label}`);
      } else if (evt.type === "token") {
        assistant.content += evt.content || "";
        assistant.status = "";
      } else if (evt.type === "done") {
        assistant.status = "";
      } else if (evt.type === "error") {
        throw new Error(evt.message || "请求失败");
      }
      scrollToBottom();
    });
    assistant.request = null;
  } catch (err) {
    assistant.failed = true;
    if (!assistant.content) assistant.content = err.message || "网络异常";
    ElMessage.error(err.message || "网络异常");
  } finally {
    loading.value = false;
    assistant.status = "";
    scrollToBottom();
  }
};

// 将 markdown 字符串转换为安全的 HTML 字符串
const parseMarkdown = (text) => {
  if (!text) return "";
  marked.setOptions({ breaks: true }); // 把 \n 转换成 <br>
  // 使用 marked 解析，然后用 DOMPurify 清理
  const rawHtml = marked.parse(text);
  return DOMPurify.sanitize(rawHtml);
};
</script>
